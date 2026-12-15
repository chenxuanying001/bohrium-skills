---
name: sci-stats-assumption-interpreter
description: "Task-bound, assumption-gated scientific statistical analysis, read-only SQLite & exact-mirror data hygiene auditing, curvature & cluster-robust regression, parameter-matched effect-size & 95% confidence-interval estimation, Holm/BH-FDR multiplicity control, PNG+SVG diagnostic plotting, and evidence-bound contract delivery Skill. Use whenever an Agent must query, clean, reconcile, summarize, test hypotheses, estimate effect sizes/CIs, fit regressions, render diagnostic plots, or interpret scientific datasets (SQLite databases, CSV/TSV/DATA/JSON/Excel files) with deterministic reproducibility."
---

# Scientific Statistical Analysis & Evidence-Bound Interpreter (`sci-stats-assumption-interpreter`)

## Answer the scientific question first

Identify the observational unit, the requested estimand and the source of every unit. Read the actual schema; retain original labels, never substitute remembered dataset totals. For each named question give one explicit answer with the actual denominator, excluded rows, units, estimate, matching interval and test family. Use the language of the task for the final narrative. Report a neutral finding when evidence is insufficient. If an adjusted and a marginal trend disagree, compare complete-case sets, correlation among predictors and uncertainty before interpreting either.

Inspect `statistical_results.json` before closing. A group contrast can lose a level after filtering. Do not rank such contrasts alongside intact groups. Grouped regression validation must have zero overlap and fully covered validation rows in `multiple_regression.age_curvature_companion.out_of_fold_audit`. With just two age levels a log response shape is unidentifiable even if fit is excellent. Never present an observed-sample association as a causal effect. A passing schema does not show that the narrative answered every question.


## 1. Purpose & Core Scientific Guarantees

Ad-hoc LLM statistical scripts fail through seven structural errors: (1) zero-imputing missing values or dropping rows without sample-loss accounting; (2) pooling outliers into parametric means without robust diagnostics or frozen-procedure sensitivity checks; (3) conflating same-key export duplicates with distinct specimens sharing identical rounded measurements or shared-formulation clusters; (4) applying unadjusted two-sample $t$-tests to $\ge 3$ groups; (5) ignoring normality (`Shapiro-Wilk`) and homoscedasticity (`Levene`) gates; (6) reporting bare $p$-values without matched effect sizes and 95% CIs while claiming observational causality or null equivalence; and (7) analyzing disconnected SQLite lookup tables and flat CSV mirrors separately or ignoring mixed/undocumented physical units.

This Skill (`scripts/stats_toolkit.py`, `scripts/data_loader.py`, `scripts/assumption_and_stats.py`, `scripts/contract_guard.py`) enforces five end-to-end guarantees:

1. **Pin Authoritative Source, Exact Mirror Equivalence & Observation Grain (`定准源与粒度`)**: Enforces explicit source/table/SQL pins; verifies mirrors via 1-to-1 canonical column mapping and duplicate-preserving row/label/unit/missingness comparison; scopes dictionaries by canonical source path & column lineage (withholding unresolved unit conflicts); audits full-DB SQLite foreign keys under SQLite comparison semantics while preserving original group codes; and links duplicate drops and outliers via shared raw-to-clean row locators.
2. **Keep Inventory, Response, Predictors & Group Roles Disjoint (`角色严格隔离`)**: Never filters the response out when `--features` lists predictors; validates every requested column explicitly; respects negation (`"do not run regression"`); and gates `task_complete` on every expected inferential record succeeding.
3. **Diagnose Assumptions, Quantify Curvature/Dependence & Match 95% CIs (`先验假设、量效对齐`)**: Pairs every primary effect size 1-to-1 with its parameter-matched 95% CI; emits all requested features and pairwise contrasts without truncation (JSON, CSV, and Markdown); fits prespecified `ln(age)` curvature companions on identical complete cases with grouped formulation CV and Liang-Zeger CR1 cluster-robust SEs alongside HC3; and ranks findings strictly within common estimands.
4. **Checkpoint Evidence Before Rendering Dual PNG + Editable SVG Figures (`先落证据、双模出图`)**: Commits statistics, CSV tables, and pre-plot `result.json` before rendering headless Matplotlib (`3.6`–`3.11+`) `.png` previews and `.svg` vector figures (all-feature distribution grids, dimensionless pairwise contrast forest plots, per-group scale-adjusted Normal Q-Q panels, and curing-age curvature residual panels).
5. **Commit Provenance-Bound Contracts & Guard Interpretation Boundaries (`契约溯源、解读不越界`)**: Binds `.answered_leaves.json` to `(case_id, pointer, value_digest, evidence_ids)`, retains valid checkpoints if an invalid patch is rejected, promotes repaired `partial -> success` only when `schema_valid` and `task_complete` both hold, forbids observational causal claims, never equates $p \ge 0.05$ with equivalence, and distinguishes parameter 95% CIs from individual observation ranges.

---

## 2. Locate Installed Skill Root

```bash
for d in /skills/weekly-skill /app/submission .; do
  if [ -f "$d/scripts/stats_toolkit.py" ]; then SKILL_ROOT="$d"; break; fi
done
echo "Using SKILL_ROOT=$SKILL_ROOT"
```

---

## 3. Lean Harbor Execution Workflow (1-Command Default, Budget-Safe)

### Step 1 — Read `/input/case.json` & `/input/task.md`, Then Run `stats_toolkit.py run`

Read `/input/case.json` and `/input/task.md` first. Only if input tables or column names are ambiguous, run the metadata preflight check:

```bash
python3 "$SKILL_ROOT/scripts/stats_toolkit.py" preflight --case /input/case.json
```

Otherwise execute the complete pipeline directly in **one command** (passing CLI bindings whenever `task.md` names a specific relation, SQL join, group, response, or predictor set):

```bash
python3 "$SKILL_ROOT/scripts/stats_toolkit.py" run \
  --case /input/case.json \
  --work /app/work \
  --output /app/output
```

- **Supported role & source flags** (or pass `--plan /app/work/plan.json`; pass `"null"` to clear an inherited `case.json` role):
  - `--data <path>` | `--table <table_name>` | `--sql "<single read-only SELECT ...>"` | `--obs-key <id_col>`
  - `--group-col <factor_col>` | `--target-col <response_col>` | `--features <col1,col2,...>`
  - `--estimand-policy {assumption_gated,mean_primary,rank_primary}` | `--dedup-policy {auto,full_row,value_only,id_only,none}`
- **What `run` does automatically**:
  1. Writes the stdlib partial checkpoint to `/app/output/result.json`.
  2. Reconciles SQLite extracts against flat CSV/DATA mirrors, cleans sentinels/units, checkpoints computed statistics + CSV tables (`omnibus_diagnostics_*.csv`, `pairwise_contrasts_*.csv`, `regression_coefficients_*.csv`), renders `.png` + `.svg` figures, projects evidence-bound answers, and runs `finalize_result`.
  3. Prints JSON stdout showing `resolved_bindings`, `task_complete`, `schema_valid`, `strict_contract_passed`, and `remaining_unprojected_leaves`.
- **Confirm actual roles**. For a group factor and k measured traits, verify one omnibus result per requested trait and all eligible contrasts. For a continuous response, keep the response separate from predictors. Age is a covariate unless a sampling design establishes repeated measures. Count retained zero doses and inspect the joint covariate support.

### Step 2 — Patch Custom Unmapped Contract Leaves Only When Needed (`finalize --strict`)

If `stats_toolkit.py run` reports `"strict_contract_passed": true` and `/app/output/result.json` already satisfies every task question, **you are done**—inspect `/app/output/result.json` and `/app/output/analysis_report.md` once to confirm scientific accuracy.

If `remaining_unprojected_leaves` is non-empty (or `case.json` defines bespoke domain keys requiring custom prose/structure), write `/app/work/agent_patch.json` with explicit `"value"` and verified `"evidence_ids"` from `/app/work/evidence_ledger.jsonl`, then run `finalize --strict`:

```json
{
  "patches": [
    {
      "path": "/custom_contract_field",
      "value": "Evidence-grounded non-causal statistical answer citing exact estimators, units, and 95% CIs",
      "evidence_ids": ["ev_ds1_hygiene", "ev_ds1_ols_01", "ev_ds1_fig_01"]
    }
  ]
}
```

```bash
python3 "$SKILL_ROOT/scripts/contract_guard.py" finalize \
  --case /input/case.json \
  --result /app/output/result.json \
  --patch-if-present /app/work/agent_patch.json \
  --evidence /app/work/evidence_ledger.jsonl \
  --work-dir /app/work \
  --output-root /app/output \
  --strict
```

Confirm stdout reports `"strict_passed": true`, `"schema_valid": true`, `"task_complete": true`, `"unresolved_required_fields": []`, and `"missing_evidence_ids": []`.

---

## 4. Non-Negotiable Statistical & Interpretation Guardrails

1. **Estimands, Multiplicity & Sensitivity**:
   - **$k = 2$ / $k \ge 3$ independent**: Student's $t$ / Fisher ANOVA ($\omega^2$) vs Welch's $t$ / Welch ANOVA ($\eta^2$) vs Mann-Whitney $U$ ($r_{\text{rb}}$ + Hodges-Lehmann shift, noting distributional vs pure-median assumptions) / Kruskal-Wallis $H$ ($\epsilon^2 = H/(N-1)$), with within-feature and cross-feature **Holm-Bonferroni** & **BH-FDR** adjustments, marginal 95% CIs, and zero-variance Welch protection.
   - **Paired / Association / QR-OLS / Contingency**: Paired $t$ ($d_z$) vs Wilcoxon (`matched_pairs_rank_biserial_r`); Pearson $r$ (Fisher-$z$ CI) vs Spearman $\rho$ (paired bootstrap CI); QR-OLS with VIF, Koenker Breusch-Pagan, Cook's $D$ / leverage, **HC3** (or uniform **HC1** under near-unit leverage; marking singular robust Wald unavailable honestly), **CR1 cluster-robust SEs** when clustered, and `ln(age)` curvature comparisons; Fisher's Exact ($2 \times 2$, $E_{ij} < 5$) or Fixed-Margin Monte Carlo Permutation $\chi^2$ (4,000 draws) + Cramér's $V$.
   - **Frozen-Procedure Sensitivity**: Alternate-grain checks (tie deduplication, conflict exclusion, cluster-mean reweighting) freeze the primary statistical procedure and separate inference changes from observation-reweighting changes.
2. **Interpretation Boundaries (`结果解读不越界`)**:
   - Distinguish marginal correlations from conditional partial slopes within observed compositional support; never claim causality from observational/compiled datasets; never equate $p \ge 0.05$ with equivalence; and never misread a 95% parameter CI as an individual prediction range.

---

## 5. Bundled References & Synthetic Example

- Statistical decision rules, curvature/cluster OLS & CI formulas: `references/statistical_decision_rules.md`
- Provenance-bound contract validation & 7-dimension hygiene checklist: `references/harbor_contract_and_hygiene.md`
- Reproducible inline synthetic invocation & verified output: `examples/minimal_synthetic_example.md`
