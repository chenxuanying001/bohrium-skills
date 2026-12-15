# Harbor Provenance-Bound Contract Delivery & 7-Dimension Hygiene Reference (v4.0)

## 1. Harbor Contract Guard & Transactional Projector (`scripts/contract_guard.py`)

1. **1-Command Execution, Pre-Plot Checkpointing & Verified Replay**:
   - `stats_toolkit.py run` writes an immediate `<30 ms` partial checkpoint, executes hygiene + exact mirror verification + statistical inference, commits pre-plot `statistical_results.json`, CSV contrast tables, and projected `result.json`, renders dual `.png` + `.svg` figures, and runs `finalize_result`.
   - `/app/output/reproduce_analysis.py` verifies recorded input and toolkit SHA-256 fingerprints in `/app/output/executed_plan.json` (unwrapping `resolved_plan` bindings, SQL, roles, and seed) and replays into `./repro_verify_output` without clobbering `/app/output/result.json`.
2. **Exact-Alias, Task-Mode-Bound Projection (`project_analysis_to_contract`)**:
   - Uses normalized snake_case exact aliases (eliminating substring collisions such as `"ci"` inside `"significance"` or `"diagnostic"` hijacking `"regression_diagnostics"`).
   - Binds continuous-response model fields strictly to the multivariable OLS record (matching estimand, `n_valid` denominator, and `evidence_id`), leaves unmapped optional fields absent, preserves nullable array bounds (`[null, null]`), recurses through arbitrary $N$-level closed nested objects, and never marks `_default_for_schema` placeholders as answered.
3. **Provenance Sidecar & Transactional Idempotent Finalization (`finalize --strict`)**:
   - `.answered_leaves.json` (mirrored in `work_dir` and `output_dir`) binds each leaf pointer to `(case_id, run_id, value_digest, evidence_ids)` using type-exact digests (`bool:true` $\ne$ `int:1`).
   - Patches require explicit `"value"` and verified `"evidence_ids"`. Invalid patches or schema errors roll back cleanly, preserving the previous valid `result.json` on disk.
   - Final `status` is computed after patches from both `schema_valid` and `task_complete`: valid repairs automatically promote `partial -> success`, failed required analyses block `success`, and repeated `finalize` runs are strictly idempotent.

---

## 2. Seven Mandatory Scientific Audit Dimensions (`七类具体情形`)

1. **Missing Values (`缺失值`)**: Report $N_{\text{raw}}$, $N_{\text{valid}}$, $N_{\text{missing}}$ (`%`), string sentinels (`NA`, `""`, `<LOD`), and quarantined non-finite values (`±inf`), confirming zero-imputation was never used (preserving true `0.0` doses).
2. **Outliers (`异常值`)**: Separate mild-only ($1.5\times$–$3.0\times$ IQR), extreme ($>3.0\times$ IQR), and MAD ($>3.5$) counts, link every flagged row via shared `source_locator` in `/app/output/outlier_and_duplicate_ledger.json`, and run frozen-procedure extreme-outlier sensitivity.
3. **Authoritative Source, Mirrors & Replicate Grain (`数据源与重复粒度`)**: Enforce explicit `--data`/`--table`/`--sql` pins; verify mirrors via 1-to-1 column mapping + duplicate-preserving row/label/unit/missingness comparison; separate same-key repeats, same-key conflicts, excess identical full-value records (even under surrogate `id = 1..N`), 7-ingredient formulations, and 8-predictor formulation-age clusters.
4. **Statistical Assumptions (`统计假设`)**: Report per-group Shapiro-Wilk & skewness, Levene median $p$-value, contingency `min_expected_cell_count`, or regression `max_vif`, leverage/Cook's $D$, Koenker Breusch-Pagan $p$-value, and `ln(age)` curvature comparison.
5. **Chart Selection (`图表选择`)**: Render all-feature distribution overview grids, dimensionless pairwise contrast forest plots, per-group scale-adjusted Normal Q-Q panels, curing-age curvature & residual comparison plots, and hybrid Pearson/Spearman heatmaps in both `.png` and editable vector `.svg` with navigable report links.
6. **Code Execution & Reproducibility (`代码运行`)**: Deliver `environment_manifest.json`, `executed_plan.json`, `row_locator_map.json`, `cleaned_*.csv`, `omnibus_diagnostics_*.csv`, `pairwise_contrasts_*.csv`, `regression_coefficients_*.csv`, `cleaning_rules.json`, `outlier_and_duplicate_ledger.json`, `statistical_results.json`, `evidence_ledger.jsonl`, and `reproduce_analysis.py`.
7. **Database Fields & Units (`数据库字段`)**: Scope dictionaries by canonical file path & column lineage (withholding unresolved conflicting units); audit full-DB SQLite FK multiplicities under SQLite semantics; isolate lookup dimension metadata (`joined_lookup_metadata`); preserve cultivar/species group codes; normalize compatible SI units, quarantine incompatible units, and flag undocumented physical units explicitly.
