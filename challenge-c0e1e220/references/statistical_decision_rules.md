# Statistical Decision Rules, Estimands, Curvature/Cluster OLS & Guardrails (v4.0)

## 1. Pre-Test Diagnostic Gates & Prespecified Estimands

Every inferential procedure in `scripts/assumption_and_stats.py` records its `prespecified_estimand_policy` (`assumption_gated` default, `mean_primary`, or `rank_primary`) and evaluates quantitative pre-test diagnostics:

| Diagnostic Gate | Quantitative Check & Scope | Routing / Degeneracy Policy |
| --- | --- | --- |
| **Sample Size & Scale-Invariant Degeneracy** | $n_j \ge 2$ per group and relative range $\text{ptp}(x) > 10^{-13} \max(10^{-300}, |x|_{\max})$ | Protects picogram/nanometer scales ($10^{-15}$) from false zero-variance flags; prevents zero-variance Welch failures from falling through to synthetic Fisher `F=0, p=1`. |
| **Within-Group / Difference Normality** | **Shapiro-Wilk** ($3 \le n \le 5000$), **D'Agostino-Pearson $K^2$** ($n \ge 20$), skewness & excess Fisher kurtosis | Non-rejection is reported as *"normality not rejected ($p \ge 0.05$)"*. Under `assumption_gated`, routes to rank-based inference when $p_{\text{Shapiro}} < 0.05$ (outside mild large-$n$ CLT tolerance) or $n_j < 15$, while always computing mean-based companions. |
| **Homoscedasticity** | **Levene's median-centered test** (Brown-Forsythe) + **Bartlett's test** | When $p_{\text{Levene}} < 0.05$ (or `mean_primary` is requested), routes parametric inference to **Welch's $t$-test** (scale-normalized Satterthwaite $df$) or **Welch's One-Way ANOVA** (Welch 1951). |
| **Outlier Leverage & Frozen Sensitivity** | **Tukey IQR** ($1.5\times$–$3.0\times$ mild-only, $>3.0\times$ extreme) + **MAD Modified Z-score** ($>3.5$) | Preserves raw observations, links every flagged observation via `source_locator` (`raw_row_number`, `obs_key`), and re-evaluates the **exact frozen primary procedure** excluding $>3\times\text{IQR}$ points. |
| **Contingency Cell Expectations** | Minimum expected cell count $E_{ij} = R_i C_j / N$ and `% cells < 5` | $2 \times 2$ with $\min(E_{ij}) < 5$ or $N < 40$ $\to$ **Fisher's Exact Test**; sparse $R \times C$ ($>20\%$ cells $<5$ or $\min(E_{ij}) < 1$) $\to$ **Fixed-Margin Monte Carlo Permutation $\chi^2$** ($4000$ seeded draws). |
| **QR-OLS, Curvature & Cluster Dependence** | **VIF** $= 1/(1 - R_j^2)$, QR hat leverages $h_{ii}$, Cook's distance $D_i$, studentized **Koenker Breusch-Pagan** $n R^2_{\hat{e}^2 \sim X} \sim \chi^2_p$, and formulation cluster structure | Uses **HC3** (or uniform **HC1** under $h_{ii} \ge 0.9999$; marking singular robust Wald unavailable honestly); computes **Liang-Zeger CR1 cluster-robust SEs** ($t_{G-1}$) across shared ingredient formulations; and fits a prespecified **`ln(age)` curvature companion** on the identical complete-case mask with Grouped 5-Fold CV and supported `7 -> 28 day` curing contrast. |

---

## 2. Parameter-Matched Effect Sizes, Common-Estimand Ranking & 95% CIs

1. **Two Independent Groups ($k = 2$)**:
   - **Student's / Welch's $t$**: Raw mean difference $\Delta \bar{x}$ (pooled Student or Welch-Satterthwaite $t$-interval) + **Hedges' $g$** (Hedges-Olkin 95% CI).
   - **Mann-Whitney $U$**: Directional **Rank-Biserial Correlation** $r_{\text{rb}} = \frac{2 U_1}{n_1 n_2} - 1 \in [-1, +1]$ (stratified bootstrap 95% CI) + **Hodges-Lehmann location shift** $\hat{\Delta}_{\text{HL}}$ (qualified by identical-shape requirement for pure median interpretation).
2. **Three or More Independent Groups ($k \ge 3$)**:
   - **Fisher ANOVA**: **Omega-squared** $\omega^2$ + stratified bootstrap $\omega^2$ 95% CI.
   - **Welch ANOVA**: Pooled descriptive **Eta-squared** $\eta^2 = SS_B / SS_T$ + stratified bootstrap $\eta^2$ 95% CI.
   - **Kruskal-Wallis $H$**: Rank-scale **Epsilon-squared** $\epsilon^2 = H / (N - 1) = SS_B(\text{ranks}) / SS_T(\text{ranks})$ + rank-bootstrap $\epsilon^2$ 95% CI.
   - **Common-Estimand Synthesis & Post-Hoc**: Cross-feature synthesis ranks features within a common estimand ($\eta^2$ or $\epsilon^2$, never mixing incompatible raw magnitudes) and selects pairwise contrasts on rank-primary traits by $|r_{\text{rb}}|$. All pairwise tables report selected method, statistic, $df$, marginal 95% CIs (including Hedges' $g$ CI and boundary-degeneracy flags), and both within-feature and global **Holm-Bonferroni** / **BH-FDR** adjustments (recording planned and testable family sizes).
3. **Continuous Association & Multivariable Regression**:
   - **Pearson $r$** (Fisher-$z$ CI) vs **Spearman $\rho$** (paired-row bootstrap CI, `df = None`).
   - **QR-OLS**: **Adjusted $R^2$** (paired-row bootstrap CI), physical slope units (`<y_unit> per <x_unit>`), row-level HC3 95% CIs, and cluster-robust CR1 95% CIs (separating fixed-weight dependence adjustments from cluster-mean reweighting).
