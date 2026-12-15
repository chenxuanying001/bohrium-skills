# Scientific Multi-Step Data Analysis Orchestrator (`sci-multistep-analysis-orchestrator`)

Run `python3 examples/replicate_demo.py` for an offline end-to-end analysis with known counts. Use a fresh directory as an optional argument to retain the evidence. The walkthrough explains how 11 imported records yield 9 retained rows and 8 independent observations for the rate comparison.


A deterministic, stateful 5-stage scientific data analysis Skill and Python toolkit for AI Agents. It orchestrates **executed-SQL & tabular ingestion $\rightarrow$ dictionary-bound dual-source reconciliation & field/unit alignment $\rightarrow$ multi-grain PK/replicate/cluster cleaning $\rightarrow$ estimand-matched parametric/non-parametric contrasts, Z-profiles, scaled-SVD OLS & grouped-CV model comparison $\rightarrow$ cohort-verified triple-format visualization $\rightarrow$ typed canonical metric backfill & 4-dimensional contract verification**, with full-lineage SHA-256 checkpoints for zero-drift fault recovery.

---

## 1. Repository Layout (14 Pure-Text UTF-8 Files)

```text
sci-multistep-analysis-orchestrator/
├── SKILL.md                                    # Agent Skill instructions & 4-step residual-work loop
├── SUBMISSION.md                               # Contest narrative (好任务 / 好作品 / 好效果)
├── README.md                                   # Architecture, CLI manual, exit codes & boundaries
├── scripts/
│   ├── pipeline_toolkit.py                     # Unified CLI (inspect, run, run-stage, verify, self-check)
│   ├── dag_stages.py                           # Stateful 5-stage DAG engine, SQL replay & CheckpointStore
│   ├── stats_engine.py                         # Stage 3 contrasts, Z-profiles, scaled-SVD OLS & grouped CV
│   ├── plot_engine.py                          # Stage 4 cohort-matched PNG/PDF/SVG publication renderer
│   ├── consistency_verifier.py                 # Cross-stage invariant, facet cohort & PNG/SVG/PDF auditor
│   ├── contract_guard.py                       # Strict JSON Schema validator, parent projection & patch guard
│   ├── self_benchmark.py                       # Reproducible 8-suite synthetic tempdir benchmark & P0/P1 gates
│   └── package_audit.py                        # Pure-text UTF-8 / size / frontmatter / secret auditor
├── references/
│   ├── analysis_plan_schema.md                 # JSON configuration reference for custom pipeline rules
│   └── statistical_methodology_guide.md        # Statistical routing, contrasts, OLS/CV & exact metric IDs
└── examples/
    └── synthetic_minimal_walkthrough.md        # Illustrative synthetic input, typed bindings & sample output
```

---

## 2. Environment & Dependencies

- **Python**: `>= 3.10` (tested on Python `3.12`)
- **Preinstalled Scientific Stack**:
  - `numpy` (`>= 1.24`), `pandas` (`>= 2.0`), `scipy` (`>= 1.10`), `matplotlib` (`>= 3.7`), `pyyaml` (`>= 6.0`, optional stdlib fallback included)
  - Python standard library: `sqlite3`, `json`, `csv`, `hashlib`, `struct`, `zlib`, `xml.etree.ElementTree`, `tempfile`

Verify local dependencies in one command:

```bash
python3 scripts/pipeline_toolkit.py self-check
```

---

## 3. Quick Start & CLI Reference

### 3.1 Fast `<15ms` Checkpoint & Pre-Run Case Inspection (`zero matplotlib import`)

```bash
python3 scripts/pipeline_toolkit.py inspect \
  --case /input/case.json \
  --work /app/work \
  --output /app/output
```

Initializes an atomic stdlib checkpoint (`/app/output/result.json`) in `<15ms` and writes `/app/work/case_inspection.json` containing full `task.md`, `plan_proposal` (sources, SQL joins, variable roles), and `required_answer_inventory`.

### 3.2 Run Full 5-Stage Checkpointed Pipeline

```bash
python3 scripts/pipeline_toolkit.py run \
  --case /input/case.json \
  --work /app/work \
  --output /app/output
```

Optional flags:
- `--plan /app/work/analysis_plan.json`: Supply custom read-only SQL, `preferred_authority` (`sqlite` / `tabular`), role bindings, `decimal_locale`, unit conversions, post-hoc/correlation families, or cleaning policies.
- `--data-path <file.db|file.csv>`: Explicitly bind one or more data files.
- `--from-stage <1..5>`: Reuse verified upstream checkpoints `< N` and force re-execution from stage `N`.
- `--no-resume`: Ignore cached checkpoints and recompute all 5 stages from scratch.
- `--require-complete-answers`: Exit `4` if any required contract pointer remains unmapped.

### 3.3 Seal Stage 5 with Typed `agent_patch.json` & Verify Deliverables

```bash
# Re-seal Stage 5 (routes through unified Stage 5 DAG path without importing matplotlib)
python3 scripts/pipeline_toolkit.py run-stage --stage 5 \
  --case /input/case.json \
  --work /app/work \
  --output /app/output \
  --require-complete-answers

# Independently verify all cross-stage invariants, facet cohorts, SQL replay & contract validity
python3 scripts/pipeline_toolkit.py verify \
  --work /app/work \
  --output /app/output \
  --case /input/case.json \
  --require-complete-answers
```

*(Standalone `python3 scripts/contract_guard.py finalize --case /input/case.json --result /app/output/result.json --patch-if-present /app/work/agent_patch.json --output-root /app/output --work /app/work` routes through the identical Stage 5 resealing path so `result.json`, `verification_audit.json`, `pipeline_ledger.json`, and checkpoint SHA-256 never diverge.)*

### 3.4 Machine-Readable CLI Exit Codes

| Exit Code | Meaning | Action |
|---|---|---|
| `0` | All cross-stage checks passed, schema valid, patch accepted (and complete if `--require-complete-answers` set) | Ready for handoff |
| `1` | Execution or cross-stage evidence integrity failure | Inspect `verification_audit.json` |
| `2` | `output_contract` schema invalid or `agent_patch.json` **rejected** (never silently discarded) | Fix pointer/type in `agent_patch.json` (`patch_disposition.errors`) and re-run Stage 5 |
| `3` | Stale upstream checkpoint detected during `run-stage` | Run the exact `resume_command` printed in JSON stdout (e.g. `run --from-stage 2`) |
| `4` | Required contract pointers remain unmapped under `--require-complete-answers` | Populate `unresolved_required_pointers` in `agent_patch.json` |

### 3.5 Run 8-Suite Synthetic Self-Benchmark & Submission Package Audit

```bash
# Runs 8 synthetic P0/P1 acceptance suites in an OS temporary directory (zero binaries written to package)
python3 scripts/self_benchmark.py

# Audits UTF-8 purity, file count (<=50), file sizes (<=500KB / <=2MB), frontmatter, and zero secrets
python3 scripts/package_audit.py
```

---

## 4. Pipeline Artifacts & Cross-Stage Guarantees

| Stage | Work & Exported `/app/output/` Artifacts | Key Guarantees |
|---|---|---|
| **1. `ingest_align`** | `output/aligned_raw_snapshot.csv`, `output/sql_execution_log.json`, `output/source_reconciliation.json`, `output/reconciliation_discrepancies.json` | Strictly immutable Stage 1 manifest; executed-SQL double-cursor replay parity; stem-verified `<stem>_id` lookup `LEFT JOIN` with `ROW_NUMBER()` deduplication; dictionary-bound snapshot reconciliation; physical-line-preserving multiline CSV stream & locale-safe decimal parsing. |
| **2. `clean_audit`** | `output/cleaned_dataset.csv`, `output/duplicate_clusters_full.json`, `work/stage2/flagged_or_dropped_rows.csv`, `stage2_cleaning_ledger.json` | Stores `cleaned_dtype_overrides` without touching Stage 1; separates PK collisions, dependence clusters (`cluster_columns`), full-observation replicates, and predictor-only conflicts; logs both dropped and `flag_only` domain/IQR/MAD rows (`raw_n - dropped_n == cleaned_n`). |
| **3. `stats_infer`** | `output/canonical_metrics.json`, `work/stage3/stage3_stats_results.json` | Per-facet `cohort_descriptors`; raw-unit mean & Hodges–Lehmann contrasts + Tukey–Kramer / Games–Howell / Dunn post-hoc; pooled Z-profiles; seeded-bootstrap Spearman CIs & within-group Simpson's-paradox check; scaled-SVD OLS with HC3 & CR1 cluster SEs, Cook's $D$, and 5-fold composition-grouped CV model comparison. |
| **4. `visualize`** | `output/figures/*.png` (300 DPI), `*.svg` & `*.pdf`, `work/stage4/plot_manifest.json` | Okabe-Ito triple-format charts (`.png` + `.svg` + `.pdf` Type-42 fonts) with unconnected Z-intervals, 3-column paginated raw grids, equal-aspect Obs-vs-Fitted + studentized Q-Q, log10 progression strata, and verified per-facet `cohort_id` digests. |
| **5. `report_verify`** | `output/analysis_report.md`, `output/claim_manifest.json`, `output/pipeline_ledger.json`, `output/verification_audit.json`, `output/result.json` | Single-source `<!--m:metric_id-->` & typed `$metric`/`$evidence` bindings; parent-first closed-schema projection (`$ref`/`allOf`/`anyOf`/exclusive `oneOf`/`const`); PNG `IDAT` zlib + SVG XML + PDF `/Type /Page` verification; 4 orthogonal status dimensions. |

---

## 5. Limitations & Honest Failure Boundaries

- **Tabular & Relational Scope**: Built for structured tabular files and relational SQLite databases. Raw unstructured tensors, waveforms, or free-text corpora require upstream feature extraction.
- **Statistical Scope**: Covers univariate/grouped parametric & non-parametric inference, pairwise contrasts, rank/linear correlations, scaled-SVD multivariable OLS with HC3 & CR1 cluster-robust inference, and grouped-CV linear/log/interaction comparisons. Generalized linear mixed models (GLMM), survival models (Cox PH), or causal IV estimators require dedicated extensions.
- **Zero-Fabrication Degradation**: On corrupt databases, failed explicit SQL queries, missing inputs, empty tables, or aliased/collinear predictors, the engine logs explicit exception codes, emits `null` unidentifiable estimates rather than synthetic numbers, preserves partial artifacts, and sets `status` to `"partial"`.
