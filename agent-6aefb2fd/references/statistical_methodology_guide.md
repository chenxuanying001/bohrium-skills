# Statistical Methodology, Cohort Descriptors & Canonical Metric ID Guide

This reference documents the deterministic statistical algorithms in `scripts/stats_engine.py` (`Stage 3`) and `scripts/plot_engine.py` (`Stage 4`), and the exact metric ID schema in `/app/output/canonical_metrics.json`.

---

## 1. Assumption-Checked Hypothesis Testing & Estimand-Matched Contrasts

For every eligible numeric feature $X$ with $n_{\text{valid}} \ge 2$ across $\ge 2$ non-singleton groups ($n_g \ge 2$) and non-zero variance ($s^2 > 10^{-15}$):

### Step A — Prerequisite Checks & Cohort Descriptors
1. **Per-Facet Cohort Registration (`cohort_descriptors`)**: Every descriptive feature (`desc.<col>`), grouped Z-profile (`zprof.<col>`), omnibus test (`infer.<col>`), correlation pair (`corr.<x>__vs__<y>`), OLS fit (`ols.primary`), and progression stratum table (`strata.primary`) registers its exact `n`, `group_counts`, `singleton_groups`, `absent_groups`, and SHA-256 `row_digest`. Singleton groups ($n_g = 1$) are rendered as open circles without error bars (`CI = null`) and excluded cleanly from variance-based omnibus tests (`excluded_singleton_groups`).
2. **Per-Group Normality & Variance Homogeneity**: Shapiro-Wilk (`scipy.stats.shapiro`) within each group ($3 \le n_g \le 5000$, requiring $n_{\min} \ge 8$ for parametric mean routing) + median-centered Brown-Forsythe Levene test (`center="median"`, $\alpha = 0.05$).

### Step B — Two-Group Routing ($k = 2$)
- **Normal ($p_{\text{Shapiro}} \ge 0.05, n_{\min} \ge 8$) & Homoskedastic ($p_{\text{Levene}} \ge 0.05$)**: **Student two-sample $t$-test** (`stat_name = "t"`), estimand: difference in population means, effect size: **signed Hedges' $g$**.
- **Normal & Heteroskedastic ($p_{\text{Levene}} < 0.05$)**: **Welch unequal-variance $t$-test** (`stat_name = "t_Welch"`, Satterthwaite df), effect size: **signed Hedges' $g$**.
- **Non-normal OR $n_{\min} < 8$**: **Two-sided Mann-Whitney $U$ test** (`stat_name = "U"`), estimand: stochastic distributional dominance (median shift under equal-shape assumption), effect size: **signed rank-biserial correlation $r_{rb} = \frac{2 U_{A>B}}{n_A n_B} - 1 \in [-1, 1]$**.

### Step C — Multi-Group Routing ($k \ge 3$) & Matched Post-Hoc Families
- **Normal & Homoskedastic**: **One-way ANOVA $F$-test**, effect size: $\eta^2 = SS_{\text{between}} / SS_{\text{total}}$, default matched post-hoc: **Tukey–Kramer** studentized-range $p$-values (`scipy.stats.studentized_range.sf`) + Holm-adjusted pairwise $t$-tests.
- **Normal & Heteroskedastic**: **Welch (1951) heteroskedastic One-way ANOVA** ($F_{\text{Welch}}$), effect size: $\eta^2$, default matched post-hoc: **Games–Howell** heteroskedastic studentized-range $p$-values (Welch–Satterthwaite pairwise df) + Holm-adjusted Welch $t$-tests.
- **Non-normal OR $n_{\min} < 8$**: **Kruskal-Wallis $H$-test**, effect size: $\epsilon^2 = H / ((N^2 - 1)/(N + 1))$, default matched post-hoc: **tie-corrected Dunn $z$-test** on shared pooled ranks with Holm adjustment + pairwise Mann-Whitney Holm $p$-values.
- **Raw-Unit Pairwise Contrasts (`pairwise_posthoc`)**: Every group pair always reports raw-unit `mean_diff` + 95% $t$-CI, **Hodges–Lehmann median difference** (`hodges_lehmann_median_diff`) + distribution-free rank 95% CI, signed `hedges_g`, signed `signed_rank_biserial_r`, and `prob_superiority_a_gt_b` ($P(X_A > X_B) + 0.5 P(X_A = X_B)$).

### Step D — Multiplicity Control, Pooled Z-Profiles & Same-Method Sensitivity
- **Omnibus Multiplicity**: Across all $M$ tested features, computes **BH-FDR (`adj_p_bh`)** and **Holm-Bonferroni (`adj_p_holm`)**.
- **Pooled Standardized Z-Score Profiles (`standardized_profiles`)**: $Z_{ij} = (X_{ij} - \bar{X}_j) / s_j$ with per-group 95% $t$-CIs (`z_ci95_low`, `z_ci95_high`), rendered as **unconnected** horizontal interval marks (never lines connecting unrelated features) alongside `-log10(BH-FDR p)` bars and typed effect estimates.
- **Same-Group / Same-Method Sensitivity (`eval_exact_selected_group_test`)**: Re-evaluates the **exact** primary test family on the identical `included_groups` after removing cohort duplicates or IQR outliers, recomputing BH-FDR across the comparable family (marking a feature `comparison_available: false` if trimming drops a group below $n_g = 2$, never silently switching Welch ANOVA $\rightarrow$ Kruskal-Wallis).

---

## 2. Seeded Correlation CIs, Scaled-SVD OLS, Grouped-CV Model Comparison & Strata

- **Bivariate & Within-Group Correlations**:
  - Reports Pearson $r$ (Fisher-$z$ 95% CI) and Spearman $\rho$ (**seeded 250-replicate percentile bootstrap 95% CI**, resampling at `cluster_columns` grain when dependence clusters exist).
  - Evaluates up to `max_correlation_features` (default `60`, i.e., up to `1,770` pairs, covering 31+ feature panels without silent truncation).
  - On grouped datasets, decomposes pooled vs. within-group correlations (`within_group_correlations`) and flags **Simpson's-paradox sign reversals** (`simpson_sign_reversal: true`).
- **Scaled-SVD Multivariable OLS (`ols_regression_with_diagnostics`)**:
  - Column-equilibrated SVD determines unified design rank (`rank`), null-space parameter estimability (`identifiable`), and exact hat-matrix leverage $h_{ii}$.
  - Aliased/collinear terms (`identifiable: false`), exact zero-residual fits ($\text{RSS} \approx 0$), or unit-leverage points ($h_{ii} \ge 1 - 10^{-11}$) emit honest `null` SEs/$p$-values/CIs instead of synthetic $F = 10^{12}$ or $p = 0$.
  - Reports **HC3 robust SEs**, classical SEs, **CR1 mix-composition cluster-robust SEs** (`composition_cluster_robust_inference` when repeated predictor compositions exist across ages/batches), standardized $\beta$, **VIF**, **Cook's distance** ($D_i > 4/N$ count + top 1-based row locators), **internally studentized residuals** (for Q-Q diagnostics), **Koenker–Breusch–Pagan LM**, and **Shapiro-Wilk residual normality**.
- **5-Fold Composition-Grouped CV Model Comparison (`model_comparison`)**:
  - When a positive curing/progression predictor (`age > 0`, max/min ratio $\ge 10$) is present, keeps `reference_linear_age_ols` as primary reference and evaluates `log_age_ols` ($\log_e(\text{age})$) plus domain-supported `log_age_x_water_total_binder_ols` (`water / (cement + slag + fly_ash)` vs. `water / cement` denominator audit) on **identical 5-fold composition-grouped splits** (`held_out_cv_rmse`, `held_out_cv_mae`).
- **Cross-Sectional Progression Strata (`age_strata_summary`)**:
  - Summarizes per-level `n`, `mean`, `sd`, `median`, `iqr`, and 95% $t$-CI (`null` on singleton $n=1$ nodes), plotted on a numeric/log10-spaced horizontal axis when dynamic range $\ge 20\times$.

---

## 3. Exact Canonical Metric ID Reference (`canonical_metrics.json`)

Use `safe_metric_token(name)` (ASCII alphanumeric/`_`/`.`/`-` preserved as-is) when referencing metric IDs in `agent_patch.json` (`{"$metric": "<id>"}` or `{{metric:<id>}}`):

- **Row, Cleaning & Duplicate Accounting**:
  - `row.raw_n`, `row.dropped_n`, `row.cleaned_n`
  - `clean.<step_id>.dropped_n`, `clean.<step_id>.after_n` (e.g., `clean.2.2_primary_key_dedup.dropped_n`)
  - `row.feature_replicate_clusters_n`, `row.feature_replicate_excess_n`, `row.feature_replicate_member_n`, `row.same_predictor_conflict_clusters_n`
- **Group Sample Counts & Descriptives**:
  - `group.count.<group_tok>`
  - `desc.<col>.n`, `desc.<col>.mean`, `desc.<col>.sd`, `desc.<col>.median`, `desc.<col>.iqr`
  - `desc.<col>.group.<group_tok>.n`, `desc.<col>.group.<group_tok>.mean`, `desc.<col>.group.<group_tok>.sd`, `desc.<col>.group.<group_tok>.median`
- **Pooled Standardized Z-Score Profiles**:
  - `zprof.<col>.pooled_n`
  - `zprof.<col>.group.<group_tok>.z_mean`, `zprof.<col>.group.<group_tok>.z_ci95_low`, `zprof.<col>.group.<group_tok>.z_ci95_high`
- **Omnibus Group Inference & Pairwise Contrasts**:
  - `infer.<col>.valid_n`, `infer.<col>.stat`, `infer.<col>.raw_p`, `infer.<col>.adj_p_bh`, `infer.<col>.adj_p_holm`, `infer.<col>.effect_size`
  - `pw.<col>.<grpA>__vs__<grpB>.mean_diff`, `pw.<col>.<grpA>__vs__<grpB>.hedges_g`, `pw.<col>.<grpA>__vs__<grpB>.rank_biserial_r`, `pw.<col>.<grpA>__vs__<grpB>.adj_p`
- **Bivariate Correlations**:
  - `corr.<var_x>__vs__<var_y>.n`, `corr.<var_x>__vs__<var_y>.r`, `corr.<var_x>__vs__<var_y>.pearson_r`, `corr.<var_x>__vs__<var_y>.spearman_rho`, `corr.<var_x>__vs__<var_y>.adj_p_bh`, `corr.<var_x>__vs__<var_y>.adj_p_holm`
- **Multivariable OLS, Influence & Grouped-CV Model Comparison**:
  - `reg.n`, `reg.r2`, `reg.adj_r2`, `reg.rmse`, `reg.mae`, `reg.f_stat`, `reg.f_pval`, `reg.bp_lm_stat`, `reg.bp_lm_pval`, `reg.resid_shapiro_w`, `reg.resid_shapiro_p`, `reg.max_cooks_d`, `reg.influential_cooks_n`
  - `reg.coef.<term>.estimate`, `reg.coef.<term>.se_primary`, `reg.coef.<term>.se_hc3`, `reg.coef.<term>.p_val`, `reg.coef.<term>.std_beta`, `reg.coef.<term>.vif`
  - `cv.<model_id>.held_out_rmse`, `cv.<model_id>.held_out_mae`, `cv.<model_id>.in_sample_adj_r2` (`model_id` $\in$ `{reference_linear_age_ols, log_age_ols, log_age_x_water_total_binder_ols, log_age_x_water_cement_ols}`)
- **Cross-Sectional Strata**:
  - `strata.total_n`, `strata.spearman_rho`, `strata.<level_tok>.n`, `strata.<level_tok>.mean`, `strata.<level_tok>.median`
