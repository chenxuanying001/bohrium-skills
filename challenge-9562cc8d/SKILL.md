---
name: sci-dataviz-publication-skill
description: "Turn scientific SQLite databases and CSV/TSV/JSON tables into fixed-column-width publication vector & 350 DPI figures (.pdf, .svg, .png), SHA-256-verified standalone Python scripts, self-contained per-panel statistical captions, chart-selection rationales, 7-gate SVG mark-audited evidence, and contract-complete analytical answers."
---

# Scientific Data Visualization & Contract-Complete Analysis Skill (`sci-dataviz-publication-skill`)

## Review the delivered figure against its data

Start from the exact task and bind every required chart, output filename, source table and unit. Avoid replacing specified measurements with familiar public dataset values. After rendering, use `statistical_summary.json → panel_row_index` to trace a figure and panel to inclusive 1-based data records in its named CSV, excluding the header. Inspect `count_matches` and group `mean_matches` where present. If a recorded count differs, inspect the panel-specific filters before making a claim. Matrices and other multiscale views can require a separate mask per mark; consult their manifests. In the final answer distinguish foreground tests from alternatives, pointwise intervals from Holm-adjusted tests, and marginal associations from partial slopes. Use the task language and answer each named question in words with actual estimates and limitations.


## Core Execution Rule (Authoritative)
**Read the full `/input/task.md` and `/input/case.json` first.** Inventory every required question, calculation, figure, and `output_contract` constraint before running plots. Confirm the authoritative data source (using the task-specified source, reconciling SQLite against companion snapshots), relation, row grain, variable roles, documented units, and duplicate policy through `/app/work/analysis_plan.json`. Execute all planned queries and figures in one unified pass, inspect previews and `/app/work/evidence_index.json`, patch any remaining bespoke claims in `/app/work/agent_patch.json`, and do not stop until the shared completion gate reports `"case_complete": true`.

- **In Scope**: SQLite relational/dictionary querying & exact-Decimal multiset snapshot reconciliation, raw-vs-normalized duplicate cluster auditing, within-group & scaled-SVD HC3 OLS diagnostics, multi-figure task planning, deterministic chart selection & anti-pattern rejection, adapted luminance-separated colorblind-safe encoding (`ΔL* >= 15.96` + shape redundancy), fixed journal column widths (`85.0 / 120.0 / 175.0 mm`), embedded TrueType Type 42 PDF + semantic `<text>` SVG + `350 DPI` PNG, standalone reproduction scripts, and 7-gate SVG mark-level & layout auditing.
- **Out of Scope**: Wet-lab experimental design, novel estimator theory, or speculative claims unsupported by source files.

---

## Critical Path: 4-Step Plan-Driven Workflow

Let `SKILL_DIR` be `/skills/weekly-skill` (or the directory containing this `SKILL.md` in local runs). Never fabricate units or domain facts; derive all claims from actual source records.

### Step 1: Read Task & Case -> Inspect Assets & Generate Editable Plan
Read **both** `/input/case.json` and the **complete** `/input/task.md`, then initialize the partial checkpoint (`/app/output/result.json`), discover SQLite schemas/foreign keys/companion snapshots, and emit `/app/work/analysis_plan.json`:

```bash
python /skills/weekly-skill/scripts/viz_toolkit.py inspect \
  --case /input/case.json \
  --work /app/work \
  --output /app/output
```

Review `/app/work/analysis_plan.json` and confirm (editing it directly if the task specifies custom SQL joins/filters, specific `dedup_policy`, custom figure filenames/stems, or multiple figure views such as both a cultivar profile and a correlation matrix):
- `source`: selected SQLite relation, `executed_sql`, `row_grain`, `dictionary_files`, and companion snapshots.
- `dedup_policy`: `preserve_and_flag` (default; reports excess rows, participating rows, clusters, and deduplication sensitivity), `drop_exact` (drops pre-cleaning raw identical rows only), or `drop_feature_duplicates` (deduplicates non-ID measurement vectors across surrogate primary keys).
- `figure_jobs`: list of all required figures with distinct `figure_stem`s, `intent`, `chart_type` (e.g., `small_multiples_grouped_comparison`, `multiscale_profile_and_rainclouds`, `annotated_correlation_heatmap`, `multivariate_regression_diagnostics`, `multivariable_adjusted_hc3_forest`, `ordered_trend_ribbon`), and `journal_preset` (`single_col`, `one_half_col`, `double_col`).

### Step 2: Execute Unified Multi-Figure Plan & 7-Gate Mark Audit
Execute all SQL jobs, statistical tables, figure renders, standalone replay checks, and 7-gate SVG mark/layout audits on the shared cleaned dataset in a single invocation:

```bash
python /skills/weekly-skill/scripts/viz_toolkit.py run \
  --case /input/case.json \
  --work /app/work \
  --output /app/output \
  --plan /app/work/analysis_plan.json
```

What `run --plan` produces and verifies automatically:
- **Complete Statistical Sidecars**: `/app/output/data_audit_report.json` (including runtime source-ordered variant verification such as Bezdek Iris rows 35/38, exact-Decimal snapshot reconciliation, and raw/non-ID duplicate clusters) and `/app/output/statistical_summary.json` (100% of grouped features with pooled-SD Z-scores & omnibus/pairwise Holm $p$-values, or all marginal predictor correlations + column-scaled SVD multivariable OLS with HC3 robust SEs & pre-dedup $R^2$ sensitivity).
- **7-Gate Post-Render Verification per Figure**: (1) `vector_and_font_embedding` (embedded `/FontFile*` PDF streams, zero `LastResort`/Type 3 fallback, parseable SVG physical `width`), (2) `raster_dpi_and_margins` (`>= 300 DPI` & unclipped borders), (3) `typography_and_layout_integrity` (`>= 7.0 pt` floor, 2D oriented bounding-box non-overlap across ticks, headers, annotations, and legends), (4) `colorblind_and_grayscale_contrast` (`ΔL* >= 15`, SVG legend-to-series marker shape equivalence, heatmap WCAG cell contrast), (5) `source_data_to_figure_fidelity` (both plotted SVG CI endpoints, stratum nodes, heatmap cell texts, and 100% required feature coverage reconciled against source rows), (6) `self_contained_caption` (validated per panel), and (7) `standalone_reproducibility` (isolated replay subprocess check).
- **Compact Diagnostics & Exit Codes**:
  - `0`: `"case_complete": true` (all planned figures passed 7/7 gates, all artifacts valid inside `/app/output`, and all required `output_contract` JSON Pointers owned & schema-valid).
  - `2`: `"artifacts_ready": true` and `"reason_codes": ["REQUIRED_POINTERS_UNRESOLVED"]` — figures and stats are ready; author bespoke contract fields in Step 3.
  - `1`: blocking failure — inspect `reason_codes` (`FIGURE_AUDIT_OR_PLAN_INCOMPLETE`, `REFERENCED_ARTIFACT_INVALID`, `JSON_SCHEMA_VALIDATION_FAILED`, `PATCH_VALIDATION_FAILED`, `AUTHORED_CLAIMS_STALE_REVISION`, `MISSING_INPUT_DATA`) in `/app/work/evidence_index.json`.

### Step 3: Visually Inspect Previews & Patch Named Blockers
Inspect `/app/work/evidence_index.json`, `/app/work/visual_contact_sheet.png` (3-column `Original / CIE L* Grayscale / Deuteranopia` preview), `/app/output/statistical_summary.json`, and `/app/output/figure_caption.md`.
- If an additional ad-hoc figure is needed outside the plan, render and register it explicitly (note `--out-dir` and `--work`):
  ```bash
  python /skills/weekly-skill/scripts/viz_toolkit.py plot \
    --data /path/to/source.db \
    --chart-type multivariable_adjusted_hc3_forest \
    --y compressive_strength_mpa \
    --figure-stem figure_hc3 \
    --out-dir /app/output \
    --work /app/work \
    --case /input/case.json
  ```
- Write `/app/work/agent_patch.json` targeting every unresolved pointer or task-specific domain answer with exact verified numbers (either nested JSON objects or explicit JSON Pointer keys like `{"/answer": "..."}` / `{"patches": [{"op": "set", "path": "/answer", "value": "..."}]}`). Prose-only patches reuse cached figure digests without rerendering.

### Step 4: Unified Finalize & Schema/Artifact Gate
Apply `/app/work/agent_patch.json` and run the shared completion gate (validating pointer ownership, figure readiness, path-semantic `/app/output` containment, and the final serialized JSON Schema):

```bash
python /skills/weekly-skill/scripts/contract_guard.py finalize \
  --case /input/case.json \
  --result /app/output/result.json \
  --patch-if-present /app/work/agent_patch.json \
  --output-root /app/output \
  --work /app/work
```

**Do NOT stop until `finalize` exits `0` with `"case_complete": true`, `"reason_codes": []`, `"unresolved_required_fields": []`, `"schema_validation_errors": []`, and `"missing_referenced_artifacts": []`** (or, when input data is genuinely missing/corrupt, until `status` is honestly recorded as `partial`/`unverifiable` with exact diagnostics in `uncertainty`).

---

## Reference Resources
- Chart selection rules & anti-pattern rejections: `references/chart_selection_matrix.md`
- Fixed journal column widths (`85 / 120 / 175 mm`), TrueType embedding, OBB layout & adapted palette specs: `references/journal_export_specs.md`
- Within-group/SVD-HC3 assumption checks, Holm families & per-panel caption checklist: `references/statistical_annotation_guide.md`
- Synthetic illustrative invocation walkthrough: `examples/example_walkthrough.md` & `examples/minimal_case.json`
