# Scientific Data Cleaning & Provenance Auditor (`sci-data-cleaning-auditor` v3.0)

Rule-driven, 50-digit `Decimal`-backed scientific table cleaning, unified table-role & keyed-join coverage accounting, immutable source-unit harmonization, composite primary-key deduplication, component-scoped subtotal/QC auditing, and full-disk SHA-256 & snapshot-reconciled quality reporting Skill for AI Agents and scientific data engineering pipelines.

---

## 1. Directory Structure

```text
sci-data-cleaning-auditor/
├── SKILL.md                                     # Agent trigger frontmatter & 4-step case-first Harbor workflow
├── SUBMISSION.md                                # Contest narrative (好任务 / 好作品 / 好效果) & measured v3.0 results
├── README.md                                    # User & developer manual, dependencies, CLI & artifact reference
├── scripts/
│   ├── data_toolkit.py                          # Unified CLI: run, preflight, profile, clean, reconcile, query-sqlite, self-check
│   ├── ingest_profiler.py                       # Read-only SHA-256 manifest, unified table inventory & workorder compiler
│   ├── cleaning_engine.py                       # 50-digit Decimal engine, keyed joins, immutable units, tuple PK dedup & QC
│   ├── quality_reconciler.py                    # Staged writer, audit/stratum SVG+PNG plotter & full-disk verifier
│   ├── contract_guard.py                        # Pointer/scope-bound Harbor checkpoint & draft-aware schema finalizer
│   ├── self_benchmark.py                        # Pure-text 10-case independent-gold regression & baseline comparator suite
│   └── package_audit.py                         # Contest package compliance checker (UTF-8, <=50 files, <=2MB, secrets)
├── references/
│   ├── cleaning_spec_reference.md               # Declarative cleaning_spec.json, overlay, join & Data Dictionary schemas
│   ├── scientific_cleaning_rules.md             # 7-state & 4-zero rules, immutable unit math & disk verification checks
│   └── edge_cases_and_harbor_playbook.md        # Edge-case disposal matrix & 4-step Harbor execution playbook
└── examples/
    ├── minimal_example_input.json               # Synthetic dirty aggregate table + workorder + scoped bindings fixture
    └── minimal_example_output.md                # Live-regenerated v3.0 CLI walkthrough & verified output artifacts
```

---

## 2. Environment & Dependencies

- **Python**: `>= 3.10` (compatible with Python `3.10`, `3.11`, and `3.12`)
- **Zero-external-dependency core**: `ingest_profiler.py`, `cleaning_engine.py`, `quality_reconciler.py`, and `contract_guard.py` run on Python's standard library (`csv`, `decimal`, `sqlite3`, `hashlib`, `html.parser`, `datetime`, `zoneinfo`, `json`, `re`), supporting CSV/TSV/semicolon/pipe/whitespace tables, Markdown pipe tables, HTML tables, JSON/JSONL, read-only SQLite, and SVG audit/stratum charts out of the box.
- **Optional preinstalled scientific libraries (auto-detected)**:
  - `pyyaml` (`yaml`): Parses `.yaml`/`.yml` dictionaries, workorders, overlays, and `environment/resources.yaml`.
  - `openpyxl`: Reads `.xlsx`/`.xlsm` workbooks (inspecting both formulas/number formats and cached values).
  - `matplotlib`: Renders 180-DPI `qc_audit_summary.png` and optional `stratum_evidence_plot.png` alongside their `.svg` files.
  - `pymupdf` or `pdfplumber`: Extracts text and tables from optional reference `.pdf` files.

Check runtime health:

```bash
python3 -B scripts/data_toolkit.py self-check
```

---

## 3. Standard CLI Reference

### A. Harbor Container 4-Step Workflow (`run` -> `preflight` -> `clean` -> `finalize`)

```bash
# Step 1: Non-destructive result.json checkpoint + unified table inventory + draft & overlay in /app/work
python3 -B scripts/data_toolkit.py run \
  --case /input/case.json \
  --work /app/work \
  --output /app/output

# Step 2: Confirm /app/work/cleaning_overlay.json against task.md & workorder, then validate all rules in one response
python3 -B scripts/data_toolkit.py preflight \
  --case /input/case.json \
  --spec /app/work/cleaning_spec.json \
  --overlay /app/work/cleaning_overlay.json \
  --work /app/work

# Step 3: Stage in unique temp dir, verify full-disk parity, and atomically commit generation + evidence_index.json
python3 -B scripts/data_toolkit.py clean \
  --case /input/case.json \
  --spec /app/work/cleaning_spec.json \
  --overlay /app/work/cleaning_overlay.json \
  --work /app/work \
  --output /app/output

# Step 4: Bind pointers/scopes via /app/work/agent_patch.json and validate exact final serialized result.json bytes
python3 -B scripts/contract_guard.py finalize \
  --case /input/case.json \
  --result /app/output/result.json \
  --patch-if-present /app/work/agent_patch.json \
  --provenance /app/output/input_manifest.json \
  --evidence-index /app/work/evidence_index.json \
  --output-root /app/output \
  --strict
```

### B. Standalone Mode (Without a Harbor `case.json`)

```bash
python3 -B scripts/data_toolkit.py profile --input ./raw_data_dir --out ./work_dir
python3 -B scripts/data_toolkit.py clean --standalone --spec ./work_dir/cleaning_spec.json --inputs ./raw_data_dir --work ./work_dir --output ./cleaned_out
python3 -B scripts/data_toolkit.py reconcile --cleaned ./cleaned_out/cleaned_data.csv --report ./cleaned_out/quality_report.json
```

### C. Streaming Read-Only SQLite Extraction (`query-sqlite`)

```bash
python3 -B scripts/data_toolkit.py query-sqlite \
  --db ./raw_data_dir/archive.sqlite \
  --sql "SELECT sample_id, batch_id, value, unit FROM measurements ORDER BY sample_id" \
  --out ./cleaned_out/query_result.csv \
  --work ./work_dir
```

*(Streams results over a `mode=ro` URI, disambiguates duplicate column aliases against the full output namespace, verifies unchanged DB SHA-256 before publishing CSV or `.provenance.json`, records `output_csv_sha256` and `sql_null_counts` vs `empty_string_counts`, and invalidates stale success metadata on any failure class.)*

---

## 4. Published Output Artifacts Under `--output`

| Artifact | Content & Verification Scope |
| --- | --- |
| `cleaned_data.csv` (or custom `output_csv_name`) | Canonical cleaned table matching Data Dictionary schema; path preflighted against traversal and input collisions. |
| `cleaned_data_annotated.csv` | Full 7-state audit table adding `__record_id__`, `<col>__status`, `<col>__censor_limit`, `<col>__dispersion`, `__is_summary_row__`, `__rounded_to_zero_cols__`, `__exact_affine_zero_cols__`, `__shifted_from_zero_cols__`, `__censor_meta_json__`, `__dispersions_json__`, `__qc_flags__`, and `__source_locator__`. |
| `table_coverage.json` & `quarantined_rows.json` | Per-table suggested role, confirmed operation, selection rationale, and row-fate accounting; malformed ragged or non-list records quarantined with raw excerpt and physical line span. |
| `raw_snapshot.jsonl` & `cell_provenance_ledger.jsonl` | Pre-clean canonical record snapshot (distinguishing explicit `null` vs missing JSON key) and per-cell modification ledger cross-checked cell-by-cell against disk CSVs. |
| `conversion_ledger.json` | Immutable `raw_unit -> target_unit` ledger distinguishing `unit_normalization_1to1`, `dimensional_unit_conversion`, and `custom_same_unit_calibration`, with rational affine coefficients and 50-digit `unrounded_cleaned_value`. |
| `duplicate_resolution.json` & `qc_findings.json` | Duplicate-group resolution trail (including complementary dispersion donor provenance) and QC / component-scoped subtotal / uncertainty findings. |
| `quality_report.json` & `quality_report.md` | Field-level 7-state and 4-zero counts, `published_output_rows` vs `analytical_detail_rows`, SHA-256 `evidence_digests`, and Markdown tables verified cell-by-cell against JSON. |
| `generation_commit.json`, `applied_cleaning_spec.json`, `input_manifest.json`, `run_provenance.json` | Atomic generation commit marker with per-file SHA-256 inventory, exact serialized effective spec, and raw input immutability manifest. |
| `qc_audit_summary.svg`/`.png` & optional `stratum_evidence_plot.svg`/`.png` | 7-state breakdown chart plus opt-in stratum evidence plot (`render_stratum_plot: true`) showing published `± dispersion` and directional censor bounds. |

---

## 5. Known Boundaries & Self-Tests

- **Boundaries**: Does not impute missing/invalid values or infer population parameters on aggregate tables; requires explicit `mw_g_per_mol` (with optional `mw_unit`) for molar-to-mass conversions and explicit `ppm_basis` (`"aqueous"` or `"mass"`) for dimensionless `ppm`/`%` cross-basis bridges; custom JSON Schema validator covers Draft-07/2020-12 core keywords (`$ref`, `allOf`/`anyOf`/`oneOf`, `if`/`then`/`else`, `dependentRequired`, `prefixItems`/`items`, `const`/`enum`, numeric/string/array/object bounds) and reports unsupported keywords explicitly; `package_audit.py` performs heuristic secret-pattern scanning.
- **Run Self-Tests**:
  ```bash
  python3 -B scripts/self_benchmark.py
  python3 -B scripts/package_audit.py
  ```


## Revision 4 · offline verification

Run `python -B examples/test_long.py` for an isolated mixed-metric check. The inline overlay is a reusable schema example. All input and output files are temporary.
