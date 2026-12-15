# Edge-Case Disposal & Harbor 4-Step Playbook (`v3.0`)

---

## 1. Deterministic Disposal of 12 Scientific & Format Edge Cases

| Edge Case | Detection Mechanism | Deterministic Disposal & Evidence Record |
| --- | --- | --- |
| **1. Multiple SQLite DBs with Same Table Name (`north/obs.db::obs`, `south/obs.db::obs`)** | `_compute_canonical_table_ids` keys by source-relative path + table name | Assigns distinct canonical IDs (`north__obs__obs`, `south__obs__obs`) and rejects ambiguous bare `"obs"` during `preflight`. |
| **2. Mixed `metadata.xlsx` & Long-Format `metric, unit, value` Sheets** | Container-first sheet loader + narrow `_is_dictionary_headers` | Parses schema dictionary sheets as rules while keeping measurement and `metric, unit, value` sheets in `loaded_tables`. |
| **3. Reference Table with Nonoverlapping Metric (`station_reference.csv` with `elevation_m`)** | Suggested role (`candidate_lookup_dimension`) without silent exclusion | Retained in unified table inventory; enriched onto analytical rows via confirmed `table_operations` + `joins` (`many_to_one`). |
| **4. Ragged CSV/TSV Extra-Column Row (Unquoted Decimal Comma)** | Header-locked `_normalize_grid_to_table` width guard | Quarantines ragged row into `quarantined_rows.json` with `raw_excerpt` and `physical_line_span` instead of widening headers with `unnamed_col_*`. |
| **5. XLSX Uncached Formula (`=B2*2` with `None` cache) vs `0.00` Display Format** | Dual workbook pass (`data_only=False` + `data_only=True`) | Marks uncached formula as `invalid_fault` (`uncached_xlsx_formula`, distinct from blank) and preserves `1.2` + `0.00` format as `"1.20"`. |
| **6. SQLite Virtual Generated Column & User Column Named `rowid`** | `PRAGMA table_xinfo` explicit column projection + unshadowed alias check | Projects generated columns accurately and falls back to `_rowid_`/`oid` or declared PK ordering when user column `rowid` shadows SQLite `rowid`. |
| **7. Non-Integer Token (`bad-id`) in `INTEGER` Primary Key** | `_bind_single_typed_key_component` strict integer grammar | Nullifies invalid key cell (`status="invalid_fault"`, `pk_valid=False`), logs `corrupted_or_invalid_primary_key`, and excludes it from typed integer dedup/selectors. |
| **8. Inline `12.5 μg/mL` + Helper `mg/L` Under `mg/L -> mg/L` Custom Calibration** | Immutable `actual_source_unit` + physical-only 1:1 check | Logs `unit_normalization_1to1` (`raw_unit="μg/mL" -> 12.50 mg/L`) without misfiring `mg/L -> mg/L` calibration (which fires only on true `mg/L` cells). |
| **9. Unrelated Conflict on Stratum `C` During `A+B` Subtotal Audit** | Component-scoped `_resolve_scoped_components_for_column` | Binds `[A, B]` selectors before checking conflicts, verifying `A+B` cleanly while still flagging `C` in `duplicate_resolution.json`. |
| **10. Duplicates with Identical Padded Output (`12.0` vs `12.000` at 3dp) & One-Sided `± 0.05`** | Source-precision `_row_rank_key` + complementary dispersion merge | Ranks `12.000` (5 source sig figs) above `12.0` (2 sig figs) and consolidates `± 0.050` dispersion with explicit donor record ID & locator. |
| **11. Closed Contract Omitting Optional `chart_png` or Requesting Scoped Table Counts** | Required-only checkpoint + scoped `{path, evidence_file, evidence_pointer, scope}` bindings | Never materializes `chart_png: ""`; validates per-table counts against `table_coverage.json` scopes rather than rejecting them against one global count. |
| **12. SQLite Query Alias Collision (`SELECT 1 AS x, 2 AS x, 3 AS x__col2`) or Mid-Retry Failure** | `_derive_unique_sql_column_names` + unified `_record_query_failure` | Produces collision-free `["x", "x__col3", "x__col2"]`, verifies unchanged DB SHA-256 before publishing CSV, and deletes stale `.provenance.json` on any failure class. |

---

## 2. Case-First 4-Step Harbor Playbook

1. **Step 1 — Profile & Checkpoint**: `python3 -B "$SKILL_ROOT/scripts/data_toolkit.py" run --case /input/case.json --work /app/work --output /app/output`
   - Saves a required-only `partial` `/app/output/result.json` and prints table IDs/roles, required pointers, and supporting rule files.
2. **Step 2 — Review Overlay & Preflight**: Edit `/app/work/cleaning_overlay.json` after reading `/input/case.json`, `/input/task.md`, and `/app/work/workorder_compilation.json`, then run:
   - `python3 -B "$SKILL_ROOT/scripts/data_toolkit.py" preflight --case /input/case.json --spec /app/work/cleaning_spec.json --overlay /app/work/cleaning_overlay.json --work /app/work`
3. **Step 3 — Clean & Verify**: `python3 -B "$SKILL_ROOT/scripts/data_toolkit.py" clean --case /input/case.json --spec /app/work/cleaning_spec.json --overlay /app/work/cleaning_overlay.json --work /app/work --output /app/output`
   - Commits a verified generation + `/app/work/evidence_index.json` (preserving prior verified outputs on any error); run `query-sqlite` separately when SQL extraction is requested.
4. **Step 4 — Bind & Finalize**: Write `/app/work/agent_patch.json` (`bindings` + `patches`), then run:
   - `python3 -B "$SKILL_ROOT/scripts/contract_guard.py" finalize --case /input/case.json --result /app/output/result.json --patch-if-present /app/work/agent_patch.json --provenance /app/output/input_manifest.json --evidence-index /app/work/evidence_index.json --output-root /app/output --strict`
