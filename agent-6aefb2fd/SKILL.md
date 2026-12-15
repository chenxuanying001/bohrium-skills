---
name: sci-multistep-analysis-orchestrator
description: "Run a reproducible scientific workflow on SQLite, CSV, TSV and JSON data. Reconcile sources, align units, audit exclusions, test group differences or model a response, then link figures and report claims to verified metrics."
---

# Scientific Multi-Step Data Analysis Orchestrator (`sci-multistep-analysis-orchestrator`)

## 1. Decide the unit of analysis before running the workflow

Read the full case and task. Write down the requested population, observation key, group or outcome, comparison direction, units, relevant source tables, required filenames and JSON types. Use the requested language. Keep the original inputs unchanged. The pipeline is a starting point for answering the actual questions.

- Inspect the data dictionary and table keys. A group code can be numeric. A repeated patient is a cluster, not a duplicate. Use `id_columns: []` to disable inferred primary keys when none exist. For paired, repeated-measure, longitudinal or time-series questions, use a design-specific analysis with matched identifiers or the requested model. Do not present the independent-group routine as valid for dependent rows.
- Check the input preview against the full file. Tabular role candidates use up to 200 rows for files up to 4 MiB. Confirm aliases, mixed units and decimal separators. Resolve conflicting sources by the task instructions, keeping the discrepancy record. Preserve missingness unless a policy is specified. Use column-specific codes (`"missing_by_column":{"assay":[-999]}`) and `required_columns` for mandatory complete-case fields. Avoid global deletion by default.
- Distinguish rows imported, rows retained and the sample for each test. Refer to `/test_cohorts` in the Stage 5 evidence bundle. For each conclusion state the contrast direction, raw units or rank meaning, denominator, uncertainty and multiplicity family. If a requested analysis is missing, compute it with a separate reproducible script, record inputs and evidence, then fill the contract. Never use the top-ranked p-value as a substitute for the specified contrast.
- Open each requested figure and verify labels, axes and plotted counts. Check any deliverable requested in the task text even if the JSON schema omits it. Only report success after verifying every required file. If blocked, save partial evidence and explain what remains.

## 2. Locate the Installed Skill Root

```bash
for d in /skills/weekly-skill /app/submission .; do
  if [ -f "$d/scripts/pipeline_toolkit.py" ]; then SKILL_ROOT="$d"; break; fi
done
test -n "$SKILL_ROOT" || { echo "Locate the installed SKILL.md and scripts first"; exit 1; }
echo "Using SKILL_ROOT=$SKILL_ROOT"
```

---

## 3. Task-First Residual-Work Loop & Finish Gate

> **Core Execution Rule**: Read the **entire** `/input/case.json` AND `/input/task.md` first. Never assume default column roles or hardcoded dataset numbers—derive every SQL join, role binding, discrepancy locator, duplicate count, and statistical value strictly from the runtime files and `/app/output/canonical_metrics.json`.

### Step 1 — Run `early` `inspect`, Review `plan_proposal` Against Full `task.md` & Lock `analysis_plan.json`

1. Read `/input/case.json` and the **full text** of `/input/task.md` (plus `environment/resources.yaml` if present), then run `inspect` (initializes `/app/output/result.json` in `early` without loading `matplotlib`):

```bash
python3 "$SKILL_ROOT/scripts/pipeline_toolkit.py" inspect \
  --case /input/case.json \
  --work /app/work \
  --output /app/output
```

2. Compare `/app/work/case_inspection.json` (`plan_proposal` and `required_answer_inventory`) against `task.md`:
   - Confirm authoritative data source (`preferred_authority`: `"sqlite"` vs. `"tabular"`), primary table / lookup joins, and companion snapshot reconciliation target.
   - Confirm variable roles:
     - Confirmed integer-coded categorical classes (`1, 2, 3` or `0, 1, 2`, even when named `class`, `cultivar`, or `target`) **must** bind to `group_column` (`"task_type": "grouped"`), never continuous regression.
     - Continuous physical outcomes **must** bind to `target_column`, keeping discrete progression predictors as numeric predictors + `strata_column` (`"task_type": "regression"`).
     - Unique surrogate keys (`id`, `sample_id`) belong in `id_columns`; repeated subject/batch keys belong in `cluster_columns`.
   - Write `/app/work/analysis_plan.json` (see `references/analysis_plan_schema.md`) whenever explicit roles, custom read-only `sql_query`, `posthoc_method` (`"holm"` / `"tukey_kramer"` / `"games_howell"` / `"dunn_holm"`), `correlation_method`, unit conversions, `decimal_locale`, or non-default cleaning policies are required by `task.md`.

### Step 2 — Run the 5-Stage Checkpointed DAG & Inspect Residual Pointers

```bash
python3 "$SKILL_ROOT/scripts/pipeline_toolkit.py" run \
  --case /input/case.json \
  --work /app/work \
  --output /app/output
```

*(Pass `--plan /app/work/analysis_plan.json` if created; `/app/work/analysis_plan.json` is also auto-discovered when present.)*

Inspect the compact CLI JSON output:
- `unresolved_required_pointers`: lists **only** the required `output_contract` JSON pointers not yet populated by deterministic parent-evidence projection.
- Also inspect `/app/output/analysis_report.md`, `/app/output/source_reconciliation.json`, `/app/output/canonical_metrics.json`, and visually inspect `/app/output/figures/primary_analysis_figure.png` when visual tools are available.

### Step 3 — Author Typed Evidence-Bound `/app/work/agent_patch.json`

Map every pointer in `unresolved_required_pointers`—plus task-specific narrative conclusions answering every question in `task.md`—into `/app/work/agent_patch.json`. Use **typed metric/evidence bindings** so numbers never drift from `canonical_metrics.json`:

- `{"$metric": "<metric_id>"}` — injects the exact typed numeric `value` from `/app/output/canonical_metrics.json`.
- `{"$metric_formatted": "<metric_id>"}` — injects the canonical formatted string from `canonical_metrics.json`.
- `{"$evidence": "/<bundle_pointer>"}` — injects a structured subtree from the Stage 5 evidence bundle (e.g. `"/sql_query"`, `"/source_reconciliation"`, `"/duplicate_analysis"`, `"/statistical_results"`, `"/figures"`, `"/report_path"`).
- Inline string interpolation: `"Analyzed N={{metric:row.cleaned_n}} records (raw={{metric:row.raw_n}}, dropped={{metric:row.dropped_n}}); duplicate clusters={{metric:row.feature_replicate_clusters_n}} (excess={{metric:row.feature_replicate_excess_n}})."`

```json
{
  "status": "success",
  "patches": [
    {
      "path": "/cleaned_n",
      "value": {"$metric": "row.cleaned_n"}
    },
    {
      "path": "/sql_query",
      "value": {"$evidence": "/sql_query"}
    },
    {
      "path": "/conclusion",
      "value": "Case-specific synthesis answering every task.md question using {{metric:row.cleaned_n}} verified rows, SQL/snapshot reconciliation findings, sensitivity audit, and /app/output/... artifacts."
    }
  ]
}
```

**Patch Validation Rules**: Patch only declared contract pointers inside `additionalProperties: false` objects, never use negative array indices, and match exact JSON types (`boolean` vs. `string`, `integer` vs. non-integral `number`). Invalid patches are never silently discarded—Stage 5 rejects them with exit code `2` and details in `patch_disposition.errors`.

### Step 4 — Seal Stage 5 & Pass the Strict Verification Gate

```bash
python3 "$SKILL_ROOT/scripts/pipeline_toolkit.py" run-stage \
  --stage 5 \
  --case /input/case.json \
  --work /app/work \
  --output /app/output \
  --require-complete-answers

python3 "$SKILL_ROOT/scripts/pipeline_toolkit.py" verify \
  --work /app/work \
  --output /app/output \
  --case /input/case.json \
  --require-complete-answers
```

**CLI Exit Code Contract**:
- `0`: All cross-stage checks passed, contract valid, patch accepted, and all required answers populated.
- `1`: Execution or cross-stage evidence integrity error (`verification_audit.json` lists failing checks).
- `2`: `output_contract` schema violation or `agent_patch.json` rejected (`patch_disposition.errors` pinpoints the exact pointer; fix `agent_patch.json` and re-run Stage 5).
- `3`: Stale upstream checkpoint detected during `run-stage` (execute the exact `resume_command` printed in stdout, e.g. `run --from-stage 2`).
- `4`: One or more required contract pointers remain unmapped (`unresolved_required_pointers`).

---

## 4. Scientific Integrity & Failure-Handling Boundaries

1. **Runtime-Only Evidence Attribution**: Derive all row counts, version discrepancy locators, replicate clusters, and test statistics exclusively from the runtime input files and `/app/output/` artifacts (`source_reconciliation.json`, `reconciliation_discrepancies.json`, `duplicate_clusters_full.json`, `canonical_metrics.json`). Never cite memorized textbook values without runtime verification.
2. **Estimand & Design Honesty**: Distinguish mean-based parametric estimands from rank-based stochastic dominance (`Mann-Whitney U` / `Kruskal-Wallis H`), distinguish pooled marginal correlations from within-group correlations (checking `within_group_correlations.simpson_sign_reversals`), label discrete progression summaries as **unadjusted cross-sectional strata** unless longitudinal subject IDs exist, and emit `null` CIs on singleton ($n=1$) or unidentifiable/aliased nodes.
3. **Honest Degraded Status**: On corrupt SQLite files, failed explicit SQL queries, missing declared inputs, 0-row tables, or all-null/zero-variance features, preserve partial artifacts, log structured exception codes in `uncertainty`, and keep `status` as `"partial"`—never fabricating scientific data or falling through silently to an unrelated table.

---

## 5. Bundled References & Illustrative Examples

- `analysis_plan.json` configuration schema & role/policy options: `references/analysis_plan_schema.md`
- Statistical decision tree, contrasts, scaled-SVD OLS, grouped CV & exact metric IDs: `references/statistical_methodology_guide.md`
- Minimal synthetic walkthrough (clearly labeled illustrative example): `examples/synthetic_minimal_walkthrough.md`
