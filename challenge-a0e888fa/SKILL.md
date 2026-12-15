---
name: sci-data-cleaning-auditor
description: "Deterministic, rule-driven scientific data cleaning, encoding/mojibake repair, 7-state sentinel & detection-limit separation (valid vs true zero vs ND vs <LOD vs >ULOQ vs missing vs invalid), immutable source-unit 50-digit Decimal harmonization with conversion ledger, explicit table-role & keyed-join coverage accounting, composite primary-key near-duplicate resolution, component-scoped subtotal/QC auditing, and full-disk reconciled data quality reporting Skill. Activate whenever an Agent cleans, audits, merges, joins, queries, converts, or validates scientific tables, published aggregate transcriptions, CSV/TSV/XLSX/JSON/Markdown tables, or SQLite datasets."
---

# Scientific Data Cleaning & Provenance Auditor (`sci-data-cleaning-auditor` · revision 4)

## First decision — identify the table grain

Read the case, task, workorder and dictionary before choosing a key. Keep published strata separate. If a single value column contains several metrics, do not assign it one unit, one range or a population mean. Put a dictionary-derived mapping on the value column. For example, for a column named `value`:

```json
{"columns":{"metric":{"type":"string"},"unit":{"type":"string"},"value":{"type":"numeric","metric_by":"metric","unit_column":"unit","metric_rules":{"T":{"target_unit":"°C","decimal_places":2},"C":{"target_unit":"mg/L","min_value":0,"max_value":20,"qc_violation_policy":"nullify_invalid"}}}}}
```

Replace all labels and limits with source-backed values. The selector matches exact trimmed case-sensitive labels on the same row. Include the metric in composite keys when measurements share a sample ID. Avoid unit collisions in a shared helper. Unknown labels and measurements without source units are flagged and withheld. Set a per-rule `source_unit` only with evidence. Per-rule bounds use target units. Inspect `quality_report.json → columns → value → detail_by_metric` for scoped ranges, state counts and review locations. Use `examples/test_long.py` for a runnable example. Keep this option off for wide tables.


## 1. Purpose & Core Scientific Guarantees

Generic cleaning scripts corrupt published scientific tables by ignoring the Data Dictionary and Cleaning Workorder, filling `-999`, `ND`, and `<LOD` with column means, conflating `ND` with `0`, dropping lookup/reference tables silently, misclassifying unit-equivalent cross-table records (`12.50 mg/L` vs `12.50 μg/mL` vs `12500 μg/L`), collapsing case-sensitive SI prefixes (`mJ` vs `MJ`), double-counting `Total`/`Subtotal` rows, and emitting quality reports or `result.json` counts that contradict the published CSVs.

This Skill provides a read-only-ingest Python toolkit (`scripts/data_toolkit.py`, `scripts/ingest_profiler.py`, `scripts/cleaning_engine.py`, `scripts/quality_reconciler.py`, and `scripts/contract_guard.py`) enforcing five guarantees:

1. **Published Aggregate Table Discipline (Zero Imputation & Zero Population Inference)**: Treats published aggregate transcriptions as distinct summary strata rather than IID raw experimental replicates. Never imputes missing or invalid source cells, never infers population parameters across strata, never backfills across duplicate rows unless explicitly authorized (`merge_complementary_duplicates` defaults to `false`), and never applies unauthorized 3-sigma/IQR clipping.
2. **Unified Table Inventory & Confirmed Workorder Operations**: Indexes every discovered sheet and table by source-relative path plus sheet/table identity (preventing collisions across multiple SQLite DBs or mixed `metadata.xlsx` workbooks). Classifier output is a suggested role with reasons; confirmed `table_operations` (`append`, `join_right` with validated `joins` cardinality and unmatched policy, `reference_only`, `query_only`, `exclude`) govern table participation and emit `table_coverage.json`.
3. **Long-table metric rules & Seven-State Cell Semantics & Four-Way Zero Accounting**: Separates `valid`, `true_zero` (defined strictly from the original parsed literal before any optional float-noise repair), `not_detected` (`ND`), `below_detection_limit` (`<0.05`, `<=LOQ`), `above_quantification_limit` (`>100`, `>ULOQ`), `missing_entry` (`-999`, `NA`, blank — respecting declared categorical `allowed_values` such as `"NA"`), and `invalid_fault` (corrupted bytes, uncached XLSX formulas, ambiguous dates/commas, invalid integer PKs, or QC-nulled faults). Tracks `true_zero`, `exact_affine_zero_count` (`273.15 K -> 0.00 °C`, `32 °F -> 0.00 °C`), `rounded_to_zero_count`, and `source_zero_shifted_nonzero_count` (`0 °C -> 32.00 °F`) distinctly.
4. **Immutable Source Units & 50-Digit `Decimal` Arithmetic**: Keeps each cell's actual source unit immutable and logs `unit_normalization_1to1` (`μg/mL -> mg/L`), `dimensional_unit_conversion`, and `custom_same_unit_calibration` as distinct events with rational affine coefficients (`5/9`, `-160/9`) and unrounded values under a unified 50-digit `Decimal` context.
5. **Staged Generation Commit & Scope-Bound Contract Finalization**: Stages outputs in a unique temporary directory, verifies per-record disk parity across CSVs, `raw_snapshot.jsonl`, ledgers, `table_coverage.json`, `applied_cleaning_spec.json` SHA-256, and Markdown tables, commits atomically via `generation_commit.json` (preserving the prior verified generation if a retry fails), and binds `result.json` pointers by scope without materializing unrequested optional paths.

---

## 2. Locate the Installed Skill Root

```bash
for d in /skills/weekly-skill /app/submission .; do
  if [ -f "$d/scripts/data_toolkit.py" ]; then SKILL_ROOT="$d"; break; fi
done
echo "Using SKILL_ROOT=$SKILL_ROOT"
```

---

## 3. Case-First 4-Step Harbor Workflow

> **Runtime Rule**: Never look for a `quality-gold.md` file at runtime; `/input/case.json`, `/input/task.md`, actual `/input/` datasets, Data Dictionary, and Cleaning Workorder are the sole source of truth. Rerunning `run` preserves any reviewed `/app/work/cleaning_spec.json` and `/app/work/cleaning_overlay.json` unless `--overwrite-spec` is passed.

### Step 1 — Profile and Checkpoint

```bash
python3 -B "$SKILL_ROOT/scripts/data_toolkit.py" run \
  --case /input/case.json \
  --work /app/work \
  --output /app/output
```

Prints a compact JSON summary of discovered table IDs and suggested roles, required contract pointers, actionable rule diagnostics (`fatal_rule_errors`, `fatal_data_errors`, `optional_reference_warnings`), and the exact supporting rule files, while saving on disk:
- `/app/output/result.json`: Non-destructive `partial` checkpoint materializing **only** `required` schema properties (never pre-filling optional artifact paths with `""`).
- `/app/work/ingest_profile.json`, `/app/work/workorder_compilation.json`, `/app/work/cleaning_spec.draft.json`, `/app/work/cleaning_spec.json`, and `/app/work/cleaning_overlay.json`.

### Step 2 — Review the Overlay & Run Preflight

1. Read `/input/case.json`, `/input/task.md`, `/app/work/workorder_compilation.json` (checking every `needs_mapping` / `blocked` instruction locator), and the supporting Data Dictionary and Cleaning Workorder files.
2. Put confirmed overrides into `/app/work/cleaning_overlay.json` (or `/app/work/cleaning_spec.json`; full schema in `references/cleaning_spec_reference.md`):
   - **Table roles & joins**: Confirm `include_table_ids`, `table_operations` (`append`, `join_right`, `reference_only`, `query_only`, `exclude`), and `joins` (`left_table`, `right_table`, `on`, `how`, `cardinality`, `unmatched_policy`). Every declared table ID must exist unambiguously.
   - **Keys & duplicate policy**: Confirm `primary_key` (include all composite key columns such as `["sample_id", "batch_id"]`), `normalize_pk_case` (`"upper"` / `"lower"` / `"preserve"`), `source_priority`, `merge_complementary_duplicates`, `dedup_strategy` (`"source_priority_then_completeness"` / `"most_complete_first"` / `"highest_precision_first"`), and `conflict_policy`.
   - **Units, censors, QC & subtotals**: Confirm `columns` (`type`, `source_unit`, `target_unit`, `unit_column`, `unit_source_precedence`, `decimal_places`, `min_value`/`max_value` with `min_inclusive`/`max_inclusive`, `mw_g_per_mol`/`mw_unit`, `ppm_basis`, `lod`/`loq`/`uloq`, `aggregation_rule`, `allowed_values`, `aliases`), `custom_unit_conversions`, `cross_column_rules`, and component-scoped `summary_checks`.
   - **Visual or contract exports (only when requested)**: Set `"render_stratum_plot": true` + `"plot_spec": {"column": "<metric>"}` when visual stratum evidence is requested; set `"contract_exports"` (`cleaning_log`, `quarantined_rows`, `reconciliation_report`) or `"file_overrides"` (encoding/delimiter) when required.
3. Validate all rules and unresolved directives in one preflight response:

```bash
python3 -B "$SKILL_ROOT/scripts/data_toolkit.py" preflight \
  --case /input/case.json \
  --spec /app/work/cleaning_spec.json \
  --overlay /app/work/cleaning_overlay.json \
  --work /app/work
```

### Step 3 — Clean and Verify (Plus Scoped SQLite Query When Requested)

```bash
python3 -B "$SKILL_ROOT/scripts/data_toolkit.py" clean \
  --case /input/case.json \
  --spec /app/work/cleaning_spec.json \
  --overlay /app/work/cleaning_overlay.json \
  --work /app/work \
  --output /app/output
```

Publishes a verified generation (`generation_commit.json`, `quality_report.json`, `table_coverage.json`, ledgers, and `/app/work/evidence_index.json`).
- **SQLite queries**: When `case.json` or `task.md` requests a SQL query, inspect `sqlite_schema` in `ingest_profile.json`, include `ORDER BY` when row order matters, and run:
  ```bash
  python3 -B "$SKILL_ROOT/scripts/data_toolkit.py" query-sqlite \
    --db /input/<archive.sqlite> \
    --sql "SELECT ... ORDER BY ..." \
    --out /app/output/<query_result.csv> \
    --work /app/work
  ```
  Verify SQLite outputs in their own scope via `<query_result>.provenance.json` (`status == "ok"`, `db_sha256_verified_unchanged == true`, `output_csv_sha256`, `sql_null_counts`); never pass a query CSV to `reconcile --report quality_report.json`.
- **Unsupported bespoke operations**: If a workorder requires an unsupported operation that cannot be expressed cleanly via rules or a small verified `/app/work/` read-only adapter, record the affected rule, verified partial artifacts, and exact blocker in `uncertainty` immediately and finalize with `"status": "partial"`.

### Step 4 — Bind Evidence by Pointer & Scope, Then Finalize

Inspect required pointers via `python3 -B "$SKILL_ROOT/scripts/contract_guard.py" inspect --case /input/case.json`, then write `/app/work/agent_patch.json` combining artifact pointer `bindings` and/or literal `patches`:
- Match exact metric scopes: `published_output_rows` vs `analytical_detail_rows` (under `summary_row_policy: "keep_flagged"`), table-scoped counts (`scope: "table:<table_id>"` from `table_coverage.json`) vs global report counts, `unit_conversions_in_cleaned_rows` vs `unit_conversions_all_staged_rows`, and `quantitative_numeric_count` vs `final_non_null_count`.
- Omit optional artifact keys that were not produced or requested.

```json
{
  "status": "success",
  "bindings": [
    {
      "path": "/cleaned_row_count",
      "evidence_file": "/app/output/quality_report.json",
      "evidence_pointer": "/row_accounting/analytical_detail_rows",
      "scope": "global"
    }
  ],
  "patches": [
    {
      "path": "/cleaned_csv_path",
      "value": "/app/output/cleaned_data.csv"
    }
  ]
}
```

Finalize and validate the exact serialized `/app/output/result.json` bytes:

```bash
python3 -B "$SKILL_ROOT/scripts/contract_guard.py" finalize \
  --case /input/case.json \
  --result /app/output/result.json \
  --patch-if-present /app/work/agent_patch.json \
  --provenance /app/output/input_manifest.json \
  --evidence-index /app/work/evidence_index.json \
  --output-root /app/output \
  --strict
```

Confirm exit code `0` (`schema_valid: true`, `evidence_complete: true`, `contract_conflicts: []`, `task_complete: true`), or inspect remaining pointer/scope diagnostics and read back `/app/output/result.json`.

---

## 4. Bundled References, Example & Verification

- Declarative spec, compact overlay & Data Dictionary schemas: `references/cleaning_spec_reference.md`
- Seven-state rules, immutable source-unit math & disk reconciliation checks: `references/scientific_cleaning_rules.md`
- Edge-case disposal & Harbor execution playbook: `references/edge_cases_and_harbor_playbook.md`
- Runnable live CLI walkthrough: `examples/minimal_example_input.json` and `examples/minimal_example_output.md`
- Self-tests (`10/10` independent-gold regression suite & package compliance audit):
  - `python3 -B "$SKILL_ROOT/scripts/self_benchmark.py"`
  - `python3 -B "$SKILL_ROOT/scripts/package_audit.py"`
