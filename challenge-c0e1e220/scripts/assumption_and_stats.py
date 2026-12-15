#!/usr/bin/env python3
"""Assumption-Gated Statistical Inference, Curvature/Cluster OLS, Multiplicity & Plot Engine (v4.0).

Key v4.0 upgrades:
1. Uniform exact-fit OLS record schema (`rmse=0.0`, `p_value=None`, explicit unavailable inference)
   eliminating downstream synthesis/rendering KeyErrors.
2. Concrete curvature & cluster dependence suite:
   - Prespecified `ln(age)` companion fit on the EXACT same complete-case mask as raw-age OLS,
     Grouped 5-Fold CV by 7-ingredient formulation key, and supported `7 -> 28 day` age contrast.
   - Vectorized Liang-Zeger CR1 cluster-robust covariance alongside row-level HC3 reference, plus
     leverage (`h_ii`), Cook's distance (`D_i`), and top influential observation locators.
3. Zero-variance Welch/Fisher guard (never falls through to synthetic `F=0, p=1`), prespecified
   estimand routing (`assumption_gated`, `mean_primary`, `rank_primary`), common-estimand ranking,
   pairwise boundary-degeneracy flags, planned-vs-testable multiplicity summaries, frozen-procedure
   alternate-grain extraction, and `include_posthoc=False` fast omnibus-only sensitivity mode.
4. Upgraded diagnostic figures exported in BOTH high-DPI `.png` and editable vector `.svg`:
   all-feature distribution overview grids (>=3 features: Iris 4-feature & Wine 13-feature),
   dimensionless pairwise contrast interval forest plots, within-group standardized Q-Q panels
   (decoupling heteroscedasticity from non-normality), and Concrete age-curvature residual panels.
"""
from __future__ import annotations

import itertools
import math
from pathlib import Path
from typing import Any
import warnings

import numpy as np
import pandas as pd
from scipy import stats

VALID_MULTIPLICITY_METHODS = {"bonferroni", "holm", "bh", "fdr_bh", "benjamini-hochberg"}
DIMENSIONLESS_EFFECTS = {
    "Hedges' g",
    "Cohen's d",
    "Cohen's d_z",
    "rank_biserial_r",
    "matched_pairs_rank_biserial_r",
    "omega_squared",
    "eta_squared",
    "epsilon_squared",
    "Pearson r",
    "Spearman rho",
    "Kendall tau_b",
    "Adjusted R^2",
    "Cramér's V",
}


def _fmt_p(p: float | None) -> str:
    if p is None or (isinstance(p, float) and not math.isfinite(p)):
        return "unavailable"
    return f"{p:.4g}"


def _is_effectively_constant(x: np.ndarray) -> bool:
    if x.size <= 1:
        return True
    ptp = float(np.ptp(x))
    if ptp == 0.0:
        return True
    scale = max(1e-300, float(np.max(np.abs(x))))
    return ptp <= 1e-13 * scale


def _is_boundary_degenerate_ci(ci: list[float | None]) -> bool:
    return (
        len(ci) == 2
        and ci[0] is not None
        and ci[1] is not None
        and abs(float(ci[1]) - float(ci[0])) <= 1e-12
    )


# ---------------------------------------------------------------------------
# Multiplicity Adjustment (Exact Holm-Bonferroni & Benjamini-Hochberg FDR)
# ---------------------------------------------------------------------------

def adjust_pvalues(
    pvals: list[float | None],
    method: str = "holm",
    use_planned_family_size: bool = False,
) -> list[float | None]:
    """Adjust a planned family of p-values while recording/handling untestable slots deterministically."""
    m_norm = method.lower()
    if m_norm not in VALID_MULTIPLICITY_METHODS:
        raise ValueError(f"Unsupported multiplicity method: {method!r}. Expected one of {sorted(VALID_MULTIPLICITY_METHODS)}")

    valid_idx: list[int] = []
    valid_vals: list[float] = []
    for i, p in enumerate(pvals):
        if p is None:
            continue
        fp = float(p)
        if not math.isfinite(fp):
            continue
        if fp < -1e-12 or fp > 1.0 + 1e-12:
            raise ValueError(f"Invalid p-value {fp} outside [0, 1] at index {i}")
        valid_idx.append(i)
        valid_vals.append(min(1.0, max(0.0, fp)))

    m_testable = len(valid_idx)
    if m_testable == 0:
        return [None for _ in pvals]
    m_eff = len(pvals) if use_planned_family_size else m_testable
    raw = np.array(valid_vals, dtype=float)
    if m_eff == 1 and m_testable == 1:
        out: list[float | None] = [None for _ in pvals]
        out[valid_idx[0]] = float(raw[0])
        return out

    order = np.argsort(raw)
    sorted_p = raw[order]

    if m_norm == "bonferroni":
        adj_sorted = np.minimum(1.0, sorted_p * m_eff)
    elif m_norm == "holm":
        mult = np.arange(m_eff, m_eff - m_testable, -1, dtype=float)
        adj_sorted = np.minimum(1.0, np.maximum.accumulate(sorted_p * mult))
    else:
        ranks = np.arange(1, m_testable + 1, dtype=float)
        q = sorted_p * (float(m_eff) / ranks)
        adj_sorted = np.minimum(1.0, np.minimum.accumulate(q[::-1])[::-1])

    unsorted = np.empty(m_testable, dtype=float)
    unsorted[order] = adj_sorted
    out = [None for _ in pvals]
    for pos, orig_i in enumerate(valid_idx):
        out[orig_i] = float(unsorted[pos])
    return out


def summarize_multiplicity_family(pvals: list[float | None]) -> dict[str, Any]:
    planned_m = len(pvals)
    testable_m = sum(1 for p in pvals if p is not None and math.isfinite(float(p)))
    return {
        "planned_family_size_m": planned_m,
        "testable_family_size_m": testable_m,
        "untestable_excluded_count": planned_m - testable_m,
        "missing_test_handling": "adjust_over_testable_m_with_untestable_recorded_as_null",
        "holm": adjust_pvalues(pvals, method="holm"),
        "bh_fdr": adjust_pvalues(pvals, method="bh"),
        "holm_conservative_planned_m": adjust_pvalues(pvals, method="holm", use_planned_family_size=True),
        "bh_fdr_conservative_planned_m": adjust_pvalues(pvals, method="bh", use_planned_family_size=True),
    }


# ---------------------------------------------------------------------------
# Normality, Outlier & Descriptive Statistics Primitives
# ---------------------------------------------------------------------------

def check_normality(values: np.ndarray, seed: int = 42) -> dict[str, Any]:
    """Run guarded Shapiro-Wilk, D'Agostino-Pearson, skewness, and kurtosis diagnostics."""
    x = np.asarray(values, dtype=float)
    x = x[np.isfinite(x)]
    n = int(x.size)
    if n < 3:
        return {
            "n": n,
            "testable": False,
            "normality_not_rejected": False,
            "is_normal": False,
            "verdict": "insufficient_sample_size_n_lt_3",
            "shapiro_stat": None,
            "shapiro_p": None,
            "dagostino_stat": None,
            "dagostino_p": None,
            "skewness": None,
            "excess_kurtosis": None,
        }
    if _is_effectively_constant(x):
        return {
            "n": n,
            "testable": False,
            "normality_not_rejected": False,
            "is_normal": False,
            "verdict": "zero_variance_constant_values",
            "shapiro_stat": None,
            "shapiro_p": None,
            "dagostino_stat": None,
            "dagostino_p": None,
            "skewness": 0.0,
            "excess_kurtosis": 0.0,
        }

    skew_val = float(stats.skew(x, bias=False)) if n >= 3 else None
    kurt_val = float(stats.kurtosis(x, fisher=True, bias=False)) if n >= 4 else None
    if skew_val is not None and not math.isfinite(skew_val):
        skew_val = None
    if kurt_val is not None and not math.isfinite(kurt_val):
        kurt_val = None

    if n <= 5000:
        sw_res = stats.shapiro(x)
        sw_stat, sw_p = float(sw_res.statistic), float(sw_res.pvalue)
        sw_subsampled = False
    else:
        rng = np.random.default_rng(seed)
        sub = rng.choice(x, size=5000, replace=False)
        sw_res = stats.shapiro(sub)
        sw_stat, sw_p = float(sw_res.statistic), float(sw_res.pvalue)
        sw_subsampled = True

    if not math.isfinite(sw_p):
        sw_stat, sw_p = None, None

    dag_stat, dag_p = (None, None)
    if n >= 20:
        try:
            dag_res = stats.normaltest(x)
            if math.isfinite(float(dag_res.pvalue)):
                dag_stat, dag_p = float(dag_res.statistic), float(dag_res.pvalue)
        except Exception:
            pass

    severe_shape = (skew_val is not None and abs(skew_val) > 1.0) or (kurt_val is not None and abs(kurt_val) > 2.5)
    formal_not_rejected = sw_p is not None and sw_p >= 0.05
    clt_eligible = (n >= 50) and not severe_shape and (skew_val is not None and abs(skew_val) <= 0.75)

    if formal_not_rejected and not severe_shape:
        not_rejected = True
        verdict = "normality_not_rejected"
    elif clt_eligible and not formal_not_rejected:
        not_rejected = False
        verdict = "mild_departure_clt_borderline"
    else:
        not_rejected = False
        verdict = "normality_rejected_or_skewed"

    return {
        "n": n,
        "testable": True,
        "normality_not_rejected": not_rejected,
        "is_normal": not_rejected,
        "clt_borderline": bool(clt_eligible and not formal_not_rejected),
        "verdict": verdict,
        "shapiro_stat": round(sw_stat, 6) if sw_stat is not None else None,
        "shapiro_p": sw_p,
        "shapiro_subsampled_5000": sw_subsampled,
        "dagostino_stat": round(dag_stat, 6) if dag_stat is not None else None,
        "dagostino_p": dag_p,
        "skewness": round(skew_val, 6) if skew_val is not None else None,
        "excess_kurtosis": round(kurt_val, 6) if kurt_val is not None else None,
    }


def detect_outliers(
    series: pd.Series,
    include_all_rows: bool = False,
    row_locator_map: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Detect mild-only (1.5x-3.0x IQR), extreme (>3.0x IQR), and MAD (>3.5) outliers with source locators."""
    s_num = pd.to_numeric(series, errors="coerce")
    s_num = s_num[np.isfinite(s_num)]
    n = int(len(s_num))
    if n < 4:
        return {
            "n_evaluated": n,
            "iqr_mild_only_count": 0,
            "iqr_extreme_count": 0,
            "iqr_mild_count": 0,
            "mad_outlier_count": 0,
            "outlier_pct": 0.0,
            "bounds_1_5_iqr": [None, None],
            "bounds_3_0_iqr": [None, None],
            "flagged_examples": [],
        }

    vals = s_num.to_numpy(dtype=float)
    idxs = s_num.index.tolist()
    q25, med, q75 = np.percentile(vals, [25.0, 50.0, 75.0])
    iqr = float(q75 - q25)
    lo_15, hi_15 = float(q25 - 1.5 * iqr), float(q75 + 1.5 * iqr)
    lo_30, hi_30 = float(q25 - 3.0 * iqr), float(q75 + 3.0 * iqr)
    scale = max(1e-300, float(np.max(np.abs(vals))))

    mad = float(np.median(np.abs(vals - med)))
    if mad > 1e-13 * scale:
        mod_z = 0.67448975 * (vals - med) / mad
        mad_mask = np.abs(mod_z) > 3.5
    else:
        mod_z = np.zeros_like(vals)
        mad_mask = np.zeros(n, dtype=bool)

    if iqr > 1e-13 * scale:
        iqr_15_mask = (vals < lo_15) | (vals > hi_15)
        iqr_30_mask = (vals < lo_30) | (vals > hi_30)
    else:
        iqr_15_mask = np.zeros(n, dtype=bool)
        iqr_30_mask = np.zeros(n, dtype=bool)

    mild_only_mask = iqr_15_mask & (~iqr_30_mask)
    union_mask = iqr_15_mask | mad_mask

    all_flagged: list[dict[str, Any]] = []
    for pos in np.where(union_mask)[0]:
        raw_idx_val = idxs[pos]
        clean_idx = int(raw_idx_val) if isinstance(raw_idx_val, (int, np.integer)) else None
        loc_info = (
            row_locator_map[clean_idx]
            if (row_locator_map is not None and clean_idx is not None and 0 <= clean_idx < len(row_locator_map))
            else {"clean_row_index": clean_idx if clean_idx is not None else str(raw_idx_val)}
        )
        all_flagged.append(
            {
                "row_index": clean_idx if clean_idx is not None else str(raw_idx_val),
                "source_locator": loc_info,
                "value": float(vals[pos]),
                "iqr_mild_only": bool(mild_only_mask[pos]),
                "iqr_extreme": bool(iqr_30_mask[pos]),
                "mad_modified_z": round(float(mod_z[pos]), 4) if mad > 1e-13 * scale else None,
            }
        )

    out: dict[str, Any] = {
        "n_evaluated": n,
        "iqr_mild_only_count": int(np.sum(mild_only_mask)),
        "iqr_extreme_count": int(np.sum(iqr_30_mask)),
        "iqr_mild_count": int(np.sum(iqr_15_mask)),
        "mad_outlier_count": int(np.sum(mad_mask)),
        "total_flagged_count": len(all_flagged),
        "outlier_pct": round(float(len(all_flagged) / n * 100.0), 3),
        "bounds_1_5_iqr": [round(lo_15, 6), round(hi_15, 6)] if iqr > 0 else [None, None],
        "bounds_3_0_iqr": [round(lo_30, 6), round(hi_30, 6)] if iqr > 0 else [None, None],
        "flagged_examples": all_flagged[:20],
    }
    if include_all_rows:
        out["all_flagged_rows"] = all_flagged
    return out


def compute_descriptive_stats(
    series: pd.Series,
    unit: str | None = None,
    seed: int = 42,
    n_boot: int = 1200,
    include_all_outliers: bool = False,
    row_locator_map: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute parametric & non-parametric descriptive statistics with honest n=1 handling."""
    n_total = int(len(series))
    s_num = pd.to_numeric(series, errors="coerce")
    s_finite = s_num[np.isfinite(s_num)]
    n = int(len(s_finite))
    n_missing = n_total - n

    if n == 0:
        return {
            "status": "no_valid_numeric_observations",
            "unit": unit,
            "n_total": n_total,
            "n_valid": 0,
            "n_missing": n_missing,
        }

    x = s_finite.to_numpy(dtype=float)
    mean_v = float(np.mean(x))
    is_const = _is_effectively_constant(x)

    if n >= 2:
        sd_v: float | None = float(np.std(x, ddof=1))
        se_v: float | None = float((sd_v or 0.0) / math.sqrt(n))
        if not is_const and se_v and se_v > 0.0:
            t_crit = float(stats.t.ppf(0.975, df=n - 1))
            mean_ci: list[float | None] = [round(mean_v - t_crit * se_v, 6), round(mean_v + t_crit * se_v, 6)]
        else:
            mean_ci = [None, None]
    else:
        sd_v = None
        se_v = None
        mean_ci = [None, None]

    q05, q25, med_v, q75, q95 = [float(v) for v in np.percentile(x, [5.0, 25.0, 50.0, 75.0, 95.0])]
    iqr_v = q75 - q25
    mad_v = float(np.median(np.abs(x - med_v)))
    trim10_v = float(stats.trim_mean(x, 0.10))

    if n >= 3 and not is_const:
        rng = np.random.default_rng(seed)
        boots = np.median(rng.choice(x, size=(n_boot, n), replace=True), axis=1)
        med_ci: list[float | None] = [round(float(np.percentile(boots, 2.5)), 6), round(float(np.percentile(boots, 97.5)), 6)]
    else:
        med_ci = [None, None]

    norm_info = check_normality(x, seed=seed)
    outlier_info = detect_outliers(s_finite, include_all_rows=include_all_outliers, row_locator_map=row_locator_map)
    preferred_center = (
        "mean_sd"
        if (norm_info.get("normality_not_rejected") and outlier_info["iqr_extreme_count"] == 0)
        else "median_iqr_plus_mean_sd"
    )

    return {
        "status": "ok",
        "unit": unit,
        "unit_note": unit if unit else "unspecified_in_source",
        "n_total": n_total,
        "n_valid": n,
        "n_missing": n_missing,
        "missing_pct": round(n_missing / max(1, n_total) * 100.0, 3),
        "zero_within_sample_variance": is_const and n >= 2,
        "preferred_summary_metric": preferred_center,
        "mean": round(mean_v, 6),
        "sd": round(sd_v, 6) if sd_v is not None else None,
        "se": round(se_v, 6) if se_v is not None else None,
        "mean_ci_95": mean_ci,
        "trimmed_mean_10pct": round(trim10_v, 6),
        "median": round(med_v, 6),
        "median_ci_95_bootstrap": med_ci,
        "median_ci_bootstrap_draws": n_boot if (n >= 3 and not is_const) else 0,
        "iqr": round(iqr_v, 6),
        "q25": round(q25, 6),
        "q75": round(q75, 6),
        "q05": round(q05, 6),
        "q95": round(q95, 6),
        "mad": round(mad_v, 6),
        "min": round(float(np.min(x)), 6),
        "max": round(float(np.max(x)), 6),
        "normality": norm_info,
        "outliers": outlier_info,
    }


# ---------------------------------------------------------------------------
# Effect Size & Scale-Invariant Confidence Interval Helpers
# ---------------------------------------------------------------------------

def _magnitude_hedges_g(g: float | None) -> str:
    if g is None:
        return "undefined (zero pooled variance)"
    ag = abs(g)
    if ag < 0.20:
        return "negligible conventional band (|g| < 0.20)"
    if ag < 0.50:
        return "small conventional band (0.20 <= |g| < 0.50)"
    if ag < 0.80:
        return "medium conventional band (0.50 <= |g| < 0.80)"
    return "large conventional band (|g| >= 0.80)"


def _magnitude_rank_biserial(r_rb: float | None) -> str:
    if r_rb is None:
        return "undefined"
    ar = abs(r_rb)
    if ar < 0.11:
        return "negligible conventional band (|r_rb| < 0.11)"
    if ar < 0.28:
        return "small conventional band (0.11 <= |r_rb| < 0.28)"
    if ar < 0.43:
        return "medium conventional band (0.28 <= |r_rb| < 0.43)"
    return "large conventional band (|r_rb| >= 0.43)"


def _magnitude_eta_sq(eta2: float | None) -> str:
    if eta2 is None:
        return "undefined"
    if eta2 < 0.01:
        return "negligible variance-explained band (< 0.01)"
    if eta2 < 0.06:
        return "small variance-explained band (0.01 - 0.06)"
    if eta2 < 0.14:
        return "medium variance-explained band (0.06 - 0.14)"
    return "large variance-explained band (>= 0.14)"


def _magnitude_corr(r: float | None) -> str:
    if r is None:
        return "undefined"
    ar = abs(r)
    if ar < 0.10:
        return "negligible conventional band (|r| < 0.10)"
    if ar < 0.30:
        return "weak conventional band (0.10 <= |r| < 0.30)"
    if ar < 0.50:
        return "moderate conventional band (0.30 <= |r| < 0.50)"
    if ar < 0.70:
        return "moderately strong conventional band (0.50 <= |r| < 0.70)"
    return "strong conventional band (|r| >= 0.70)"


def _hedges_g_and_ci(x1: np.ndarray, x2: np.ndarray) -> dict[str, Any]:
    n1, n2 = len(x1), len(x2)
    m1, m2 = float(np.mean(x1)), float(np.mean(x2))
    c1, c2 = _is_effectively_constant(x1), _is_effectively_constant(x2)
    if c1 and c2:
        return {"cohens_d": None, "hedges_g": None, "ci_95": [None, None], "magnitude": "undefined (zero pooled variance)"}
    v1 = 0.0 if c1 else float(np.var(x1, ddof=1))
    v2 = 0.0 if c2 else float(np.var(x2, ddof=1))
    df = n1 + n2 - 2
    s_pool = math.sqrt(((n1 - 1) * v1 + (n2 - 1) * v2) / max(1, df))
    if s_pool == 0.0:
        return {"cohens_d": None, "hedges_g": None, "ci_95": [None, None], "magnitude": "undefined (zero pooled variance)"}
    d = (m1 - m2) / s_pool
    j_corr = 1.0 - (3.0 / (4.0 * df - 1.0)) if df > 1 else 1.0
    g = j_corr * d
    se_g = math.sqrt((n1 + n2) / (n1 * n2) + (g * g) / (2.0 * (n1 + n2)))
    ci: list[float | None] = [round(g - 1.959964 * se_g, 6), round(g + 1.959964 * se_g, 6)]
    return {
        "cohens_d": round(d, 6),
        "hedges_g": round(g, 6),
        "ci_95": ci,
        "ci_method": "Hedges_Olkin_large_sample_normal_approximation",
        "magnitude": _magnitude_hedges_g(g),
    }


def _hodges_lehmann_and_rank_biserial(
    x1: np.ndarray,
    x2: np.ndarray,
    u_stat: float,
    seed: int = 42,
    n_boot: int = 800,
) -> dict[str, Any]:
    n1, n2 = len(x1), len(x2)
    r_rb = (2.0 * u_stat) / (n1 * n2) - 1.0
    cles = u_stat / (n1 * n2)

    rng = np.random.default_rng(seed)
    exact_hl = n1 * n2 <= 250_000
    if exact_hl:
        diffs = np.subtract.outer(x1, x2).ravel()
        hl_shift = float(np.median(diffs))
    else:
        i1 = rng.integers(0, n1, size=200_000)
        i2 = rng.integers(0, n2, size=200_000)
        hl_shift = float(np.median(x1[i1] - x2[i2]))

    actual_draws = min(n_boot, 600) if (n1 + n2) > 300 else n_boot
    if n1 * n2 <= 20_000:
        b_r_arr = np.empty(actual_draws, dtype=float)
        b_hl_arr = np.empty(actual_draws, dtype=float)
        chunk = max(25, min(200, 1_500_000 // max(1, n1 * n2)))
        pos = 0
        while pos < actual_draws:
            cur_b = min(chunk, actual_draws - pos)
            bx1 = rng.choice(x1, size=(cur_b, n1), replace=True)
            bx2 = rng.choice(x2, size=(cur_b, n2), replace=True)
            dmat = bx1[:, :, None] - bx2[:, None, :]
            bu = np.sum(dmat > 0.0, axis=(1, 2)) + 0.5 * np.sum(dmat == 0.0, axis=(1, 2))
            b_r_arr[pos : pos + cur_b] = (2.0 * bu) / (n1 * n2) - 1.0
            b_hl_arr[pos : pos + cur_b] = np.median(dmat.reshape(cur_b, n1 * n2), axis=1)
            pos += cur_b
        r_ci: list[float | None] = [round(float(np.percentile(b_r_arr, 2.5)), 6), round(float(np.percentile(b_r_arr, 97.5)), 6)]
        hl_ci: list[float | None] = [round(float(np.percentile(b_hl_arr, 2.5)), 6), round(float(np.percentile(b_hl_arr, 97.5)), 6)]
    else:
        actual_draws = min(actual_draws, 400)
        b_r_list: list[float] = []
        b_hl_list: list[float] = []
        sub_k = 5000
        for _ in range(actual_draws):
            bx1 = rng.choice(x1, size=n1, replace=True)
            bx2 = rng.choice(x2, size=n2, replace=True)
            bu_f = float(stats.mannwhitneyu(bx1, bx2, alternative="two-sided").statistic)
            b_r_list.append((2.0 * bu_f) / (n1 * n2) - 1.0)
            b_hl_list.append(float(np.median(bx1[rng.integers(0, n1, sub_k)] - bx2[rng.integers(0, n2, sub_k)])))
        r_ci = [round(float(np.percentile(b_r_list, 2.5)), 6), round(float(np.percentile(b_r_list, 97.5)), 6)]
        hl_ci = [round(float(np.percentile(b_hl_list, 2.5)), 6), round(float(np.percentile(b_hl_list, 97.5)), 6)]

    return {
        "rank_biserial_r": round(r_rb, 6),
        "rank_biserial_ci_95": r_ci,
        "rank_biserial_ci_boundary_degenerate": _is_boundary_degenerate_ci(r_ci),
        "common_language_effect_size": round(cles, 6),
        "hodges_lehmann_median_diff": round(hl_shift, 6),
        "hodges_lehmann_ci_95": hl_ci,
        "hodges_lehmann_exact_pairs": exact_hl,
        "bootstrap_attempted_draws": actual_draws,
        "bootstrap_valid_draws": actual_draws,
        "bootstrap_resampling_unit": "stratified_independent_groups",
        "bootstrap_seed": seed,
        "magnitude": _magnitude_rank_biserial(r_rb),
    }


def _welch_satterthwaite_df_and_ci(
    x1: np.ndarray,
    x2: np.ndarray,
    equal_var: bool = False,
) -> tuple[float, float | None, list[float | None]]:
    """Scale-invariant Welch-Satterthwaite or pooled Student df and raw mean-difference 95% CI."""
    n1, n2 = len(x1), len(x2)
    m1, m2 = float(np.mean(x1)), float(np.mean(x2))
    diff = m1 - m2
    c1, c2 = _is_effectively_constant(x1), _is_effectively_constant(x2)
    if c1 and c2:
        return diff, None, [None, None]
    v1 = 0.0 if c1 else float(np.var(x1, ddof=1))
    v2 = 0.0 if c2 else float(np.var(x2, ddof=1))

    if equal_var:
        df = float(n1 + n2 - 2)
        sp2 = ((n1 - 1) * v1 + (n2 - 1) * v2) / max(1.0, df)
        se = math.sqrt(sp2 * (1.0 / n1 + 1.0 / n2))
    else:
        se1, se2 = v1 / n1, v2 / n2
        scale = max(se1, se2)
        if scale <= 0.0 or not math.isfinite(scale):
            return diff, None, [None, None]
        a, b = se1 / scale, se2 / scale
        denom = (a * a) / max(1, n1 - 1) + (b * b) / max(1, n2 - 1)
        df = ((a + b) ** 2) / denom if denom > 0.0 else None
        se = math.sqrt(se1 + se2)

    if df is None or se <= 0.0 or not math.isfinite(se):
        return diff, df, [None, None]
    t_crit = float(stats.t.ppf(0.975, df=df))
    return diff, df, [round(diff - t_crit * se, 6), round(diff + t_crit * se, 6)]


def welch_anova_oneway(groups: list[np.ndarray]) -> dict[str, Any]:
    """Scale-invariant exact Welch (1951) heteroscedasticity-robust One-Way ANOVA F-test."""
    k = len(groups)
    ns = np.array([len(g) for g in groups], dtype=float)
    if k < 2 or np.any(ns < 2):
        return {"status": "insufficient_group_sample_size"}
    if any(_is_effectively_constant(g) for g in groups):
        return {"status": "degenerate_zero_group_variance"}

    means = np.array([np.mean(g) for g in groups], dtype=float)
    vars_g = np.array([np.var(g, ddof=1) for g in groups], dtype=float)
    v_scale = float(np.median(vars_g))
    if v_scale <= 0.0 or not math.isfinite(v_scale):
        return {"status": "degenerate_zero_group_variance"}
    norm_vars = vars_g / v_scale

    w = ns / norm_vars
    w_sum = float(np.sum(w))
    mean_w = float(np.sum(w * means) / w_sum)
    term = float(np.sum(((1.0 - w / w_sum) ** 2) / (ns - 1.0)))
    denom = 1.0 + (2.0 * (k - 2.0) / (k * k - 1.0)) * term
    num = float(np.sum(w * (((means - mean_w) ** 2) / v_scale)) / (k - 1.0))
    if denom <= 0.0 or term <= 0.0:
        return {"status": "degenerate_welch_denominator"}

    f_stat = num / denom
    df1 = float(k - 1)
    df2 = float((k * k - 1.0) / (3.0 * term))
    p_val = float(stats.f.sf(f_stat, df1, df2))
    return {
        "status": "ok",
        "f_stat": round(f_stat, 6),
        "df1": df1,
        "df2": round(df2, 4),
        "p_value": p_val,
    }


def _fisher_z_ci(r: float, n: int) -> list[float | None]:
    if n <= 3 or not math.isfinite(r):
        return [None, None]
    if abs(r) >= 1.0:
        s = 1.0 if r > 0 else -1.0
        return [s, s]
    z = math.atanh(r)
    se = 1.0 / math.sqrt(n - 3)
    lo, hi = math.tanh(z - 1.959964 * se), math.tanh(z + 1.959964 * se)
    return [round(lo, 6), round(hi, 6)]


# ---------------------------------------------------------------------------
# Scientific Interpretation Guardrails & Case-Grounded Synthesis
# ---------------------------------------------------------------------------

def build_interpretation_guardrail(
    *,
    test_name: str,
    p_value: float | None,
    adjusted_p_value: float | None,
    effect_size_name: str,
    effect_size_value: float | None,
    effect_magnitude: str,
    ci_95: list[float | None],
    unit: str | None,
    study_design: str = "observational_or_cross_sectional",
    extra_limitations: list[str] | None = None,
) -> dict[str, Any]:
    """Generate strict, non-overclaiming scientific prose keeping dimensionless effects unit-free."""
    p_ref = adjusted_p_value if adjusted_p_value is not None else p_value
    alpha = 0.05
    is_dimless = any(effect_size_name.startswith(de) for de in DIMENSIONLESS_EFFECTS)
    unit_clause = (
        f" [measurement unit: {unit}; standardized effect is dimensionless]"
        if (unit and is_dimless)
        else (f" [unit: {unit}]" if unit else " [measurement unit undocumented in source; confirm before external reporting]")
    )

    if p_ref is None or p_value is None:
        sig_statement = (
            f"Parametric/sampling p-value for ({test_name}) is unavailable due to zero within-group variance, "
            f"exact noiseless fit, singular covariance, or insufficient observations ({effect_size_name}={effect_size_value}, 95% CI={ci_95}){unit_clause}."
        )
    elif p_ref < alpha:
        if "negligible" in effect_magnitude:
            sig_statement = (
                f"Statistically detectable at alpha=0.05 ({test_name}, raw p={p_value:.4g}"
                + (f", multiplicity-adjusted p={adjusted_p_value:.4g}" if adjusted_p_value is not None else "")
                + f"), BUT effect magnitude falls in the {effect_magnitude} ({effect_size_name}={effect_size_value}, 95% CI={ci_95}){unit_clause}. "
                "Do NOT equate small p-value under large N with substantive practical importance."
            )
        else:
            sig_statement = (
                f"Statistically significant difference/association at alpha=0.05 ({test_name}, raw p={p_value:.4g}"
                + (f", multiplicity-adjusted p={adjusted_p_value:.4g}" if adjusted_p_value is not None else "")
                + f") with {effect_magnitude} ({effect_size_name}={effect_size_value}, 95% CI={ci_95}){unit_clause}."
            )
    else:
        raw_vs_adj_note = (
            f" (note: raw unadjusted p={p_value:.4g} did not survive multiplicity correction adjusted p={adjusted_p_value:.4g})"
            if (adjusted_p_value is not None and p_value < alpha <= adjusted_p_value)
            else ""
        )
        sig_statement = (
            f"Insufficient statistical evidence to reject the null hypothesis at alpha=0.05 ({test_name}, raw p={p_value:.4g}"
            + (f", multiplicity-adjusted p={adjusted_p_value:.4g}" if adjusted_p_value is not None else "")
            + f", {effect_size_name}={effect_size_value}, 95% CI={ci_95}){raw_vs_adj_note}{unit_clause}. "
            "IMPORTANT: p >= 0.05 does NOT prove zero effect or equivalence; inspect the 95% CI bounds for plausible parameter values."
        )

    limitations = [
        "95% CI interpretation boundary: The 95% confidence interval reflects estimation precision for the population parameter, NOT the range of 95% of individual observations.",
    ]
    if study_design != "verified_randomized_experiment":
        limitations.append(
            "Non-causal boundary: Dataset is observational/compiled without verified randomized intervention; findings represent statistical association or distributional difference, NOT causal proof ('不构成因果证明')."
        )
    if not unit:
        limitations.append("Unit provenance warning: Physical measurement unit was undocumented in input metadata.")
    if _is_boundary_degenerate_ci(ci_95):
        limitations.append(
            f"Bootstrap boundary-degeneracy note: Empirical 95% CI {ci_95} collapsed at an extreme boundary due to complete sample rank separation or zero bootstrap variation."
        )
    if extra_limitations:
        for lim in extra_limitations:
            if lim not in limitations:
                limitations.append(lim)

    return {
        "practical_interpretation": sig_statement,
        "causal_claim_permitted": study_design == "verified_randomized_experiment",
        "null_equivalence_claimed": False,
        "ci_parameter_vs_individual_note": "95% CI bounds the population parameter estimate, not individual specimen values.",
        "limitations": limitations,
    }


def refresh_interpretation_after_adjustment(test_rec: dict[str, Any]) -> None:
    """Re-synchronize prose after family-wise multiplicity adjusted_p_value is attached."""
    if test_rec.get("status") != "ok":
        return
    preserved_lims = [
        lim
        for lim in test_rec.get("limitations", [])
        if not lim.startswith(("95% CI interpretation boundary:", "Non-causal boundary:", "Unit provenance warning:", "Bootstrap boundary-degeneracy note:"))
    ]
    updated = build_interpretation_guardrail(
        test_name=test_rec["test_name"],
        p_value=test_rec.get("p_value", test_rec.get("exact_p_value")),
        adjusted_p_value=test_rec.get("adjusted_p_value"),
        effect_size_name=test_rec.get("effect_size_name", ""),
        effect_size_value=test_rec.get("effect_size_value"),
        effect_magnitude=test_rec.get("effect_magnitude", ""),
        ci_95=test_rec.get("ci_95", [None, None]),
        unit=test_rec.get("unit"),
        study_design="verified_randomized_experiment" if test_rec.get("causal_claim_permitted") else "observational_or_cross_sectional",
        extra_limitations=preserved_lims,
    )
    test_rec.update(updated)


def _common_group_ranking_metric(gt: dict[str, Any]) -> float:
    """Return a common-estimand ranking score so mixed primary routes are never ranked on incompatible scales."""
    if gt.get("design") == "multi_independent_groups" and isinstance(gt.get("omnibus_companions"), dict):
        return float(gt["omnibus_companions"].get("eta_squared") or 0.0)
    if gt.get("design") == "two_independent_groups" and isinstance(gt.get("sensitivity_checks"), dict):
        hg = gt["sensitivity_checks"].get("welch_t_reference", {}).get("hedges_g")
        if hg is not None:
            return abs(float(hg))
    return abs(float(gt.get("effect_size_value") or 0.0))


def _common_rank_omnibus_metric(gt: dict[str, Any]) -> float:
    if gt.get("design") == "multi_independent_groups" and isinstance(gt.get("omnibus_companions"), dict):
        return float(gt["omnibus_companions"].get("epsilon_squared") or 0.0)
    if gt.get("design") == "two_independent_groups" and isinstance(gt.get("sensitivity_checks"), dict):
        rb = gt["sensitivity_checks"].get("mann_whitney_reference", {}).get("rank_biserial_r")
        if rb is not None:
            return abs(float(rb))
    return abs(float(gt.get("effect_size_value") or 0.0))


def _best_interval(coef: dict[str, Any], reg: dict[str, Any]) -> tuple[list, str]:
    for k, label in (("ci_95_cluster_cr1","Cluster-CR1"), ("ci_95_hc3_reference","HC3"),
                     ("ci_95",reg.get("se_inference_type","model"))):
        ci=coef.get(k)
        if ci and len(ci)==2 and all(v is not None and math.isfinite(v) for v in ci):
            return ci, f"{label} 95% CI"
    return [None,None],"unavailable 95% CI"


def synthesize_dataset_findings(dsa: dict[str, Any]) -> str:
    """Produce an evidence-linked scientific synthesis ranked strictly within common estimands."""
    n_rows = dsa.get("clean_shape", {}).get("rows", 0)
    variant = dsa.get("duplicate_audit", {}).get("verified_dataset_variant")
    parts: list[str] = []

    if variant:
        parts.append(f"Verified dataset grain `{variant}` (analyzed N={n_rows}).")
    else:
        parts.append(f"Analyzed dataset `{dsa.get('table_name')}` (N={n_rows}).")

    ok_gtests = [g for g in dsa.get("group_comparisons", []) if g.get("status") == "ok" and g.get("effect_size_value") is not None]
    if ok_gtests:
        # A metric with missing observations can lose an entire group. Only compare
        # effect magnitudes on a common scale and with the same group labels.
        cohorts = {}
        for gt in ok_gtests:
            key = (gt["group_col"], gt.get("design"), tuple(sorted(str(g) for g in gt["n_per_group"])))
            cohorts.setdefault(key, []).append(gt)
        top = ok_gtests[0]
        for cohort_idx, (key, tests) in enumerate(cohorts.items()):
            is_eta = all(isinstance(g.get("omnibus_companions"),dict)
                         and g["omnibus_companions"].get("eta_squared") is not None for g in tests)
            is_g = all((g.get("sensitivity_checks") or {}).get("welch_t_reference",{}).get("hedges_g") is not None
                       for g in tests)
            rankable = (is_eta or is_g) and len(tests)>1
            ranked = sorted(tests, key=_common_group_ranking_metric,reverse=True) if rankable else tests
            leader = ranked[0]
            if cohort_idx==0:
                top = leader
            unit = leader.get("unit") or "unit undocumented"
            loss = n_rows - sum(leader["n_per_group"].values())
            bits = [f"By `{key[0]}` across {len(tests)} feature(s) with the same group labels"]
            if rankable:
                scale = "pooled eta^2" if is_eta else "|Hedges' g|"
                bits.append(f"{scale} ranges from {_common_group_ranking_metric(ranked[-1]):.5g} "
                            f"(`{ranked[-1]['target_col']}`) to {_common_group_ranking_metric(leader):.5g} "
                            f"(`{leader['target_col']}`)")
            elif len(tests)>1:
                bits.append("no common effect scale, reported in source order")
            p_adj=leader.get("family_p_bh_fdr")
            p_holm=leader.get("family_p_holm")
            bits.append(f"`{leader['target_col']}` [{unit}] uses n={leader['n_per_group']} "
                        f"({loss} omitted from {n_rows} cleaned rows), {leader['test_name']}, raw p={_fmt_p(leader['exact_p_value'])}, "
                        f"{leader['effect_size_name']}={leader['effect_size_value']}, marginal 95% CI={leader['ci_95']}")
            if p_adj is not None or p_holm is not None:
                bits.append(f"family BH-FDR p={_fmt_p(p_adj)}, Holm p={_fmt_p(p_holm)}")
            if len(leader["n_per_group"])==2:
                names=list(leader.get("groups") or leader["n_per_group"])
                if leader.get("mean_difference") is not None:
                    bits.append(f"sample mean difference {names[0]} minus {names[1]} = {leader['mean_difference']} [{unit}]")
                if leader.get("ci_95") in ([-1.0,-1.0],[1.0,1.0]) and "biserial" in leader["effect_size_name"]:
                    bits.append("rank interval collapsed at complete sample separation; population separation remains uncertain")
            parts.append("; ".join(bits)+".")
        u_top = f" {top['unit']}" if top.get("unit") else " (unit undocumented)"
        if top.get("posthoc_pairwise"):
            is_rank_posthoc = "Mann-Whitney" in str(top["posthoc_pairwise"][0].get("primary_posthoc_method", ""))
            if is_rank_posthoc:
                top_pairs = sorted(
                    top["posthoc_pairwise"],
                    key=lambda ph: (abs(float(ph.get("rank_biserial_r") or 0.0)), abs(float(ph.get("hodges_lehmann_median_diff") or 0.0))),
                    reverse=True,
                )
            else:
                top_pairs = sorted(
                    top["posthoc_pairwise"],
                    key=lambda ph: (abs(float(ph.get("hedges_g") or 0.0)), abs(float(ph.get("mean_diff") or 0.0))),
                    reverse=True,
                )
            p0 = top_pairs[0]
            degen_note = " [complete sample rank separation: bootstrap rank CI collapsed at boundary]" if p0.get("rank_biserial_ci_boundary_degenerate") else ""
            parts.append(
                f"Strongest pairwise contrast on `{top['target_col']}` ({p0['primary_posthoc_method']}): `{p0['group_a']}` vs `{p0['group_b']}` "
                f"(mean diff={p0['mean_diff']}{u_top}, marginal 95% CI={p0['mean_diff_marginal_ci_95']}, Hedges' g={p0['hedges_g']} "
                f"95% CI={p0['hedges_g_marginal_ci_95']}, Hodges-Lehmann location shift={p0['hodges_lehmann_median_diff']}{u_top} "
                f"95% CI={p0['hodges_lehmann_marginal_ci_95']}, rank-biserial r={p0['rank_biserial_r']} 95% CI={p0['rank_biserial_marginal_ci_95']}{degen_note}, "
                f"within-feature Holm p={_fmt_p(p0['p_holm'])}, global Holm p={_fmt_p(p0.get('p_holm_all_contrasts'))})."
            )

    reg = dsa.get("multiple_regression")
    ok_assocs = [a for a in dsa.get("bivariate_associations", []) if a.get("status") == "ok" and a.get("effect_size_value") is not None]
    if reg and reg.get("status") == "ok":
        y_col = reg["target_col"]
        yu = reg.get("target_unit") or "units"
        if ok_assocs:
            top_a = sorted(ok_assocs, key=lambda a: abs(float(a["spearman"]["rho"])), reverse=True)[:3]
            assoc_summ = ", ".join(
                f"`{a['x_col']}` (Spearman rho={a['spearman']['rho']:.3f}, 95% CI={a['spearman']['ci_95_paired_bootstrap']}, BH-FDR p={_fmt_p(a.get('adjusted_p_value'))})"
                for a in top_a
            )
            parts.append(f"Strongest marginal Spearman associations with `{y_col}`: {assoc_summ}.")

        if reg.get("design") == "multiple_linear_regression_exact_noiseless_fit":
            parts.append(
                f"Multivariable QR-OLS for `{y_col}` achieved an exact algebraic fit (R^2=1.0, RMSE=0.0 {yu}); "
                "parametric t/F p-values are explicitly marked unavailable due to zero residual variance."
            )
        else:
            slopes = [c for c in reg.get("coefficients", []) if c["term"] != "(Intercept)" and c.get("estimate") is not None]
            slopes_ranked = sorted(slopes, key=lambda c: abs(float(c.get("standardized_beta_dimensionless") or 0.0)), reverse=True)
            inc_notes: list[str] = []
            for sc in slopes_ranked[:3]:
                term = sc["term"]
                est = float(sc["estimate"])
                ci,ci_tag = _best_interval(sc,reg)
                unit_x = str(sc.get("unit") or "").partition(" per ")[2]
                if unit_x.lower() in {"kg/m³","kg/m^3","kg/m3"}:
                    mult, label_inc = 100.0, f"+100 {unit_x}"
                elif unit_x and unit_x != "unspecified_x":
                    mult, label_inc = 1.0, f"+1 {unit_x}"
                else:
                    mult, label_inc = 1.0, "+1 recorded unit (unit undocumented)"
                scaled_est = round(est * mult, 3)
                scaled_ci = [round(float(ci[0]) * mult, 3), round(float(ci[1]) * mult, 3)] if (ci and ci[0] is not None) else [None, None]
                inc_notes.append(f"`{term}` ({scaled_est:+} {yu} per {label_inc}, {ci_tag}={scaled_ci}, VIF={sc.get('vif')})")

            ac = reg.get("assumption_checks", {})
            rmse_v = float(reg.get("rmse") or 0.0)
            parts.append(
                f"In raw-scale multivariable QR-OLS for `{y_col}` (in-sample Adj R^2={reg['adj_r_squared']:.4f}, 95% CI={reg['ci_95']}, "
                f"RMSE={rmse_v:.3f} {yu}, covariance={reg['se_inference_type']}, max VIF={ac.get('max_vif')}), "
                f"observational conditional partial slopes (within observed mixture support) are: {', '.join(inc_notes)}."
            )

            curv = reg.get("age_curvature_companion")
            if isinstance(curv, dict) and curv.get("status") == "ok":
                ac_c = curv["supported_age_contrast"]
                parts.append(
                    f"Prespecified `ln({curv['age_col']})` curvature companion on the identical N={curv['n_complete_shared']} complete rows "
                    f"changes in-sample Adj R^2 from {curv['raw_age_adj_r2']:.4f} to {curv['log_age_adj_r2']:.4f} "
                    f"(delta={curv['delta_adj_r2']:+.4f}; {curv['grouped_cv_n_folds']}-fold CV RMSE keyed by {curv['grouped_cv_fold_key']}: "
                    f"{curv['grouped_cv_rmse_raw_age']:.3f} -> {curv['grouped_cv_rmse_log_age']:.3f} {yu}), "
                    f"estimating a {ac_c['from_age']}->{ac_c['to_age']} {ac_c['age_unit']} contrast of "
                    f"{ac_c['log_age_model_contrast']:+.2f} {yu} ({ac_c['log_interval_type']}={ac_c['log_age_contrast_ci_95']}) "
                    f"versus linear raw-age {ac_c['raw_age_model_contrast']:+.2f} {yu} ({ac_c['raw_interval_type']}={ac_c['raw_age_contrast_ci_95']}). "
                    f"{curv['shape_limit']}"
                )

        c_grain = dsa.get("duplicate_audit", {}).get("concrete_grain_audit")
        if c_grain:
            parts.append(
                f"Dependence & grain caveat: {c_grain['n_total_records']} rows span {c_grain.get('n_unique_7ingredient_formulations')} "
                f"7-ingredient formulations and {c_grain['n_unique_predictor_age_formulations']} formulation-age cells "
                f"({c_grain['exact_full_measurement_repeats']} excess identical full-value records); high mixture VIF and shared-formulation clustering require cluster-aware uncertainty and forbid causal single-ingredient extrapolation outside observed mixture support."
            )

    if dsa.get("duplicate_sensitivity"):
        dsens = dsa["duplicate_sensitivity"]
        parts.append(
            f"Alternate-grain sensitivity across `{dsens['alternate_grains_evaluated']}` (frozen primary procedures): "
            f"`all_primary_conclusions_invariant={dsens['all_primary_conclusions_invariant']}`."
        )

    parts.append(
        "Guardrails: observational/compiled data do not establish causality; p >= 0.05 never proves equivalence; and 95% CIs bound population parameters rather than individual observations."
    )
    return " ".join(parts)


# ---------------------------------------------------------------------------
# 1. Two-Group & Multi-Group Comparison Engine
# ---------------------------------------------------------------------------

def compare_independent_groups(
    df: pd.DataFrame,
    group_col: str,
    target_col: str,
    unit: str | None = None,
    study_design: str = "observational_or_cross_sectional",
    estimand_policy: str = "assumption_gated",
    include_posthoc: bool = True,
    row_locator_map: list[dict[str, Any]] | None = None,
    seed: int = 42,
    run_sensitivity: bool = True,
) -> dict[str, Any]:
    """Assumption-gated or prespecified-estimand k=2 / k>=3 group comparison with zero-var protection."""
    sub = df[[group_col, target_col]].copy()
    sub[target_col] = pd.to_numeric(sub[target_col], errors="coerce")
    n_initial = int(len(sub))
    sub = sub.dropna(subset=[group_col, target_col])
    sub = sub[np.isfinite(sub[target_col])]
    n_valid = int(len(sub))
    n_dropped_na = n_initial - n_valid

    group_levels = sorted(sub[group_col].astype(str).unique().tolist())
    k = len(group_levels)
    if k < 2:
        return {
            "status": "skipped_fewer_than_2_groups",
            "group_col": group_col,
            "target_col": target_col,
            "k_groups": k,
            "n_valid": n_valid,
        }

    group_arrays: dict[str, np.ndarray] = {}
    group_indices: dict[str, list[Any]] = {}
    per_group_stats: dict[str, Any] = {}
    for g_label in group_levels:
        g_series = sub.loc[sub[group_col].astype(str) == g_label, target_col]
        group_arrays[g_label] = g_series.to_numpy(dtype=float)
        group_indices[g_label] = g_series.index.tolist()
        per_group_stats[g_label] = compute_descriptive_stats(g_series, unit=unit, seed=seed, row_locator_map=row_locator_map)

    ns = {g: len(arr) for g, arr in group_arrays.items()}
    if any(n_g < 2 for n_g in ns.values()):
        return {
            "status": "insufficient_within_group_sample_size",
            "group_col": group_col,
            "target_col": target_col,
            "n_per_group": ns,
            "detail": "At least one group has fewer than 2 valid numeric observations.",
        }

    arrays_list = [group_arrays[g] for g in group_levels]
    grand_all = np.concatenate(arrays_list)
    if _is_effectively_constant(grand_all):
        return {
            "status": "degenerate_all_groups_identical_constant",
            "group_col": group_col,
            "target_col": target_col,
            "n_per_group": ns,
            "constant_value": float(grand_all[0]),
            "statistic": None,
            "p_value": None,
            "exact_p_value": None,
            "effect_size_value": None,
            "ci_95": [None, None],
            "detail": "All observations across all groups share the exact same constant value; inferential tests and standardized effects are undefined.",
        }

    all_norm_not_rejected = all(per_group_stats[g]["normality"]["normality_not_rejected"] for g in group_levels)
    all_norm_or_clt = all(
        per_group_stats[g]["normality"]["normality_not_rejected"] or per_group_stats[g]["normality"].get("clt_borderline", False)
        for g in group_levels
    )
    any_clt_borderline = any(per_group_stats[g]["normality"].get("clt_borderline", False) for g in group_levels)
    min_n = min(ns.values())
    const_flags = [_is_effectively_constant(a) for a in arrays_list]
    any_zero_var = any(const_flags)

    levene_stat: float | None = None
    levene_p: float | None = None
    bartlett_stat: float | None = None
    bartlett_p: float | None = None

    if not all(const_flags):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                lv = stats.levene(*arrays_list, center="median")
            if math.isfinite(float(lv.statistic)) and math.isfinite(float(lv.pvalue)):
                levene_stat, levene_p = float(lv.statistic), float(lv.pvalue)
        except Exception:
            pass
    if not any_zero_var:
        try:
            bt = stats.bartlett(*arrays_list)
            if math.isfinite(float(bt.statistic)) and math.isfinite(float(bt.pvalue)):
                bartlett_stat, bartlett_p = float(bt.statistic), float(bt.pvalue)
        except Exception:
            pass

    equal_var_not_rejected = (levene_p is not None and levene_p >= 0.05) and not any_zero_var

    assumption_summary = {
        "prespecified_estimand_policy": estimand_policy,
        "k_groups": k,
        "independence_assumed_by_design": "unverified_from_table_alone_assumed_independent_rows",
        "n_total_initial": n_initial,
        "n_valid_analyzed": n_valid,
        "n_missing_excluded": n_dropped_na,
        "n_per_group": ns,
        "all_groups_normality_not_rejected": all_norm_not_rejected,
        "all_groups_normal_or_clt_eligible": all_norm_or_clt,
        "clt_borderline_present": any_clt_borderline,
        "min_group_n": min_n,
        "any_zero_within_group_variance": any_zero_var,
        "levene_median_stat": round(levene_stat, 6) if levene_stat is not None else None,
        "levene_median_p": levene_p,
        "bartlett_stat": round(bartlett_stat, 6) if bartlett_stat is not None else None,
        "bartlett_p": bartlett_p,
        "homoscedasticity_not_rejected": equal_var_not_rejected,
    }

    extreme_drop_row_indices: list[Any] = []
    for g_label in group_levels:
        arr_g = group_arrays[g_label]
        if len(arr_g) >= 4:
            q1_g, q3_g = np.percentile(arr_g, [25.0, 75.0])
            iqr_g = q3_g - q1_g
            if iqr_g > 0.0:
                ext_mask = (arr_g < q1_g - 3.0 * iqr_g) | (arr_g > q3_g + 3.0 * iqr_g)
                for pos_e in np.where(ext_mask)[0]:
                    extreme_drop_row_indices.append(group_indices[g_label][pos_e])

    # ----------------- Case A: k == 2 Independent Groups -----------------
    if k == 2:
        g1, g2 = group_levels[0], group_levels[1]
        x1, x2 = group_arrays[g1], group_arrays[g2]

        stu_res = stats.ttest_ind(x1, x2, equal_var=True)
        stu_diff, stu_df, stu_ci = _welch_satterthwaite_df_and_ci(x1, x2, equal_var=True)

        wel_res = stats.ttest_ind(x1, x2, equal_var=False)
        wel_diff, wel_df, wel_ci = _welch_satterthwaite_df_and_ci(x1, x2, equal_var=False)
        wel_p_f = float(wel_res.pvalue) if math.isfinite(float(wel_res.pvalue)) else None
        stu_p_f = float(stu_res.pvalue) if math.isfinite(float(stu_res.pvalue)) else None

        mwu_res = stats.mannwhitneyu(x1, x2, alternative="two-sided", method="auto")

        smd = _hedges_g_and_ci(x1, x2)
        np_eff = _hodges_lehmann_and_rank_biserial(x1, x2, float(mwu_res.statistic), seed=seed)

        use_rank_2g = (
            estimand_policy == "rank_primary"
            or (estimand_policy != "mean_primary" and (any_zero_var or not all_norm_or_clt or min_n < 15))
            or wel_p_f is None
        )
        if use_rank_2g:
            primary_name = "Mann-Whitney U test (two-sided)"
            p_method = "mann_whitney_u_scipy_auto"
            why_selected = (
                "Selected rank-based Mann-Whitney U (testing stochastic dominance / rank separation) because "
                + (
                    "prespecified estimand policy requested rank_primary"
                    if estimand_policy == "rank_primary"
                    else (
                        "one group had zero within-group variance"
                        if any_zero_var
                        else (
                            "within-group normality was rejected beyond mild CLT tolerance (Shapiro-Wilk p < 0.05)"
                            if not all_norm_or_clt
                            else f"small group sample size (min n={min_n} < 15)"
                        )
                    )
                )
                + "; Welch's t-test on group means is reported alongside for estimand sensitivity."
            )
            stat_val = float(mwu_res.statistic)
            df_val: float | None = None
            p_val = float(mwu_res.pvalue)
            eff_name = "rank_biserial_r"
            eff_val = np_eff["rank_biserial_r"]
            eff_mag = np_eff["magnitude"]
            ci_primary = np_eff["rank_biserial_ci_95"]
            raw_diff_ci = wel_ci
        elif estimand_policy == "mean_primary" or not equal_var_not_rejected or any_clt_borderline or stu_p_f is None:
            primary_name = "Welch's two-sample t-test (unequal variances)"
            p_method = "welch_satterthwaite_t_distribution"
            lv_reason = (
                "prespecified mean_primary estimand policy using heteroscedasticity-robust Welch inference"
                if estimand_policy == "mean_primary"
                else (
                    "mild non-normality under large-sample CLT eligibility (n >= 50, |skew| <= 0.75)"
                    if (any_clt_borderline and equal_var_not_rejected)
                    else (
                        f"Levene's median test rejected equal variances (p={_fmt_p(levene_p)} < 0.05)"
                        if levene_p is not None
                        else "homoscedasticity diagnostic was unavailable"
                    )
                )
            )
            why_selected = f"Selected Welch's mean t-test with scale-invariant Satterthwaite df due to {lv_reason}."
            stat_val = float(wel_res.statistic)
            df_val = round(wel_df, 4) if wel_df is not None else None
            p_val = wel_p_f if wel_p_f is not None else float(mwu_res.pvalue)
            eff_name = "Hedges' g"
            eff_val = smd["hedges_g"]
            eff_mag = smd["magnitude"]
            ci_primary = smd["ci_95"]
            raw_diff_ci = wel_ci
        else:
            primary_name = "Student's two-sample t-test (equal variances)"
            p_method = "student_pooled_t_distribution"
            why_selected = (
                f"Within-group normality was not rejected (Shapiro-Wilk p >= 0.05, min n={min_n}) "
                f"and homoscedasticity was not rejected (Levene p={_fmt_p(levene_p)} >= 0.05)."
            )
            stat_val = float(stu_res.statistic)
            df_val = round(stu_df, 4) if stu_df is not None else None
            p_val = stu_p_f
            eff_name = "Hedges' g"
            eff_val = smd["hedges_g"]
            eff_mag = smd["magnitude"]
            ci_primary = smd["ci_95"]
            raw_diff_ci = stu_ci

        parametric_vs_nonparametric_agree = (
            ((wel_p_f < 0.05) == (float(mwu_res.pvalue) < 0.05)) if wel_p_f is not None else True
        )
        extra_lims: list[str] = []
        if eff_name == "rank_biserial_r":
            extra_lims.append(
                "Estimand note: Mann-Whitney U tests stochastic ordering P(X>Y) + 0.5*P(X=Y); interpreting Hodges-Lehmann shift as a pure median difference requires identical distributional shapes."
            )
        if not parametric_vs_nonparametric_agree:
            extra_lims.append(
                f"Procedure divergence note: Mean-based Welch's t-test (p={_fmt_p(wel_p_f)}) and rank-based Mann-Whitney U "
                f"(p={float(mwu_res.pvalue):.4g}) test different statistical functionals and yielded different alpha=0.05 decisions."
            )

        sensitivity: dict[str, Any] = {
            "parametric_vs_nonparametric_agree": parametric_vs_nonparametric_agree,
            "student_t_reference": {
                "t_stat": round(float(stu_res.statistic), 6) if math.isfinite(float(stu_res.statistic)) else None,
                "df": round(stu_df, 4) if stu_df is not None else None,
                "p_value": stu_p_f,
                "mean_diff_ci_95": stu_ci,
                "hedges_g": smd["hedges_g"],
                "hedges_g_ci_95": smd["ci_95"],
            },
            "welch_t_reference": {
                "t_stat": round(float(wel_res.statistic), 6) if math.isfinite(float(wel_res.statistic)) else None,
                "df": round(wel_df, 4) if wel_df is not None else None,
                "p_value": wel_p_f,
                "mean_diff": round(wel_diff, 6),
                "mean_diff_ci_95": wel_ci,
                "hedges_g": smd["hedges_g"],
                "hedges_g_ci_95": smd["ci_95"],
            },
            "mann_whitney_reference": {
                "u_stat": float(mwu_res.statistic),
                "p_value": float(mwu_res.pvalue),
                **np_eff,
            },
        }
        if run_sensitivity and extreme_drop_row_indices:
            sub_trim = sub.drop(index=extreme_drop_row_indices)
            if all((sub_trim[group_col].astype(str) == gl).sum() >= 3 for gl in group_levels):
                trim_res = compare_independent_groups(
                    sub_trim,
                    group_col,
                    target_col,
                    unit=unit,
                    study_design=study_design,
                    estimand_policy=estimand_policy,
                    include_posthoc=False,
                    seed=seed,
                    run_sensitivity=False,
                )
                if trim_res.get("status") == "ok":
                    t_p, t_eff, t_ci = extract_frozen_group_procedure(trim_res, primary_name, eff_name)
                    sensitivity["extreme_outlier_trimmed_check"] = {
                        "exclusion_rule": "within_group_outside_3_0_IQR",
                        "procedure_frozen": primary_name,
                        "estimand_retested": eff_name,
                        "actual_extreme_outliers_excluded": len(extreme_drop_row_indices),
                        "excluded_row_indices": [int(i) if isinstance(i, (int, np.integer)) else str(i) for i in extreme_drop_row_indices],
                        "effect_full": eff_val,
                        "effect_trimmed": t_eff,
                        "effect_delta": round(float(t_eff) - float(eff_val), 6) if (t_eff is not None and eff_val is not None) else None,
                        "ci_95_full": ci_primary,
                        "ci_95_trimmed": t_ci,
                        "p_full": p_val,
                        "p_trimmed": t_p,
                        "conclusion_unchanged": ((t_p < 0.05) == (p_val < 0.05)) if (t_p is not None and p_val is not None) else None,
                    }

        guard = build_interpretation_guardrail(
            test_name=primary_name,
            p_value=p_val,
            adjusted_p_value=None,
            effect_size_name=eff_name,
            effect_size_value=eff_val,
            effect_magnitude=eff_mag,
            ci_95=ci_primary,
            unit=unit,
            study_design=study_design,
            extra_limitations=extra_lims,
        )

        return {
            "status": "ok",
            "design": "two_independent_groups",
            "group_col": group_col,
            "target_col": target_col,
            "unit": unit,
            "groups": group_levels,
            "n_per_group": ns,
            "per_group_descriptives": per_group_stats,
            "assumption_checks": assumption_summary,
            "test_name": primary_name,
            "why_selected": why_selected,
            "statistic": round(stat_val, 6),
            "df": df_val,
            "p_value": p_val,
            "exact_p_value": p_val,
            "p_value_method": p_method,
            "adjusted_p_value": None,
            "effect_size_name": eff_name,
            "effect_size_value": eff_val,
            "effect_magnitude": eff_mag,
            "ci_95": ci_primary,
            "mean_difference": round(wel_diff, 6),
            "mean_difference_ci_95": raw_diff_ci,
            "hodges_lehmann_median_diff": np_eff["hodges_lehmann_median_diff"],
            "hodges_lehmann_ci_95": np_eff["hodges_lehmann_ci_95"],
            "sensitivity_checks": sensitivity,
            **guard,
        }

    # ----------------- Case B: k >= 3 Independent Groups -----------------
    N_tot = len(grand_all)
    grand_mean = float(np.mean(grand_all))
    ss_between = float(sum(len(a) * ((float(np.mean(a)) - grand_mean) ** 2) for a in arrays_list))
    ss_within = float(sum(float(np.sum((a - float(np.mean(a))) ** 2)) for a in arrays_list))
    ss_total = ss_between + ss_within
    df_between = k - 1
    df_within = N_tot - k
    ms_within = ss_within / max(1, df_within)

    eta_sq = ss_between / ss_total if ss_total > 0.0 else 0.0
    omega_sq = max(0.0, (ss_between - df_between * ms_within) / (ss_total + ms_within)) if (ss_total + ms_within) > 0.0 else 0.0

    rng = np.random.default_rng(seed)
    boot_n = 800 if N_tot <= 1500 else 400
    b_mats = [rng.choice(a, size=(boot_n, len(a)), replace=True) for a in arrays_list]
    b_all = np.concatenate(b_mats, axis=1)
    bgm = np.mean(b_all, axis=1)
    bss_b = np.zeros(boot_n, dtype=float)
    for ba in b_mats:
        bss_b += ba.shape[1] * ((np.mean(ba, axis=1) - bgm) ** 2)
    bss_t = np.sum((b_all - bgm[:, None]) ** 2, axis=1)
    bss_w = np.maximum(0.0, bss_t - bss_b)
    bms_w = bss_w / max(1, df_within)

    valid_b = bss_t > 0.0
    n_valid_b = int(np.sum(valid_b))
    if n_valid_b >= 30:
        boot_eta_arr = bss_b[valid_b] / bss_t[valid_b]
        boot_omega_arr = np.maximum(0.0, (bss_b[valid_b] - df_between * bms_w[valid_b]) / (bss_t[valid_b] + bms_w[valid_b]))
        eta_ci: list[float | None] = [round(float(np.percentile(boot_eta_arr, 2.5)), 6), round(float(np.percentile(boot_eta_arr, 97.5)), 6)]
        omega_ci: list[float | None] = [round(float(np.percentile(boot_omega_arr, 2.5)), 6), round(float(np.percentile(boot_omega_arr, 97.5)), 6)]
    else:
        eta_ci, omega_ci = [None, None], [None, None]

    b_ranks = stats.rankdata(b_all, axis=1)
    r_gm = (N_tot + 1.0) / 2.0
    rss_b = np.zeros(boot_n, dtype=float)
    col_offset = 0
    for a in arrays_list:
        ng = len(a)
        r_slice = b_ranks[:, col_offset : col_offset + ng]
        rss_b += ng * ((np.mean(r_slice, axis=1) - r_gm) ** 2)
        col_offset += ng
    rss_t = np.sum((b_ranks - r_gm) ** 2, axis=1)
    valid_r = rss_t > 0.0
    n_valid_r = int(np.sum(valid_r))
    if n_valid_r >= 30:
        boot_eps_arr = np.clip(rss_b[valid_r] / rss_t[valid_r], 0.0, 1.0)
        eps_ci: list[float | None] = [round(float(np.percentile(boot_eps_arr, 2.5)), 6), round(float(np.percentile(boot_eps_arr, 97.5)), 6)]
    else:
        eps_ci = [None, None]

    fisher_f: float | None = None
    fisher_p: float | None = None
    if not any_zero_var and ss_within > 0.0:
        f_res = stats.f_oneway(*arrays_list)
        if math.isfinite(float(f_res.statistic)) and math.isfinite(float(f_res.pvalue)):
            fisher_f, fisher_p = float(f_res.statistic), float(f_res.pvalue)

    welch_res = welch_anova_oneway(arrays_list)
    kw_obj = stats.kruskal(*arrays_list)
    kw_stat, kw_p = float(kw_obj.statistic), float(kw_obj.pvalue)
    epsilon_sq = min(1.0, kw_stat / max(1.0, N_tot - 1.0))
    eta_sq_h = max(0.0, (kw_stat - k + 1.0) / max(1.0, N_tot - k))

    extra_omnibus_lims: list[str] = []
    # Strict zero-variance & Welch-failure guard: NEVER fall through to a fabricated F=0, p=1 Fisher ANOVA!
    use_kruskal = (
        estimand_policy == "rank_primary"
        or any_zero_var
        or (estimand_policy != "mean_primary" and (not all_norm_or_clt or min_n < 15))
        or (welch_res.get("status") != "ok" and (fisher_f is None or not equal_var_not_rejected))
    )

    if use_kruskal:
        primary_name = "Kruskal-Wallis H test (omnibus rank-distribution test)"
        p_method = "asymptotic_chi2_kruskal_wallis"
        why_selected = (
            f"Multi-group design (k={k} >= 3; unadjusted two-sample t-tests are invalid). "
            "Selected Kruskal-Wallis H because "
            + (
                "prespecified estimand policy requested rank_primary"
                if estimand_policy == "rank_primary"
                else (
                    "zero within-group variance / unavailable Welch denominator occurred"
                    if (any_zero_var or welch_res.get("status") != "ok")
                    else (
                        "within-group normality was rejected (Shapiro-Wilk p < 0.05)"
                        if not all_norm_or_clt
                        else f"small group sample size (min n={min_n} < 15)"
                    )
                )
            )
            + "; mean-based ANOVA companions are reported alongside where estimable."
        )
        stat_val = kw_stat
        df_rep: Any = df_between
        p_val = kw_p
        eff_name = "epsilon_squared"
        eff_val = round(epsilon_sq, 6)
        eff_mag = _magnitude_eta_sq(epsilon_sq)
        ci_primary = eps_ci
        primary_valid_draws = n_valid_r
        use_nonparam_posthoc = True
        extra_omnibus_lims.append(
            "Rank-omnibus note: Kruskal-Wallis H and epsilon^2 summarize rank separation across groups and can reflect differences in location, spread, or distribution shape."
        )
    elif (estimand_policy == "mean_primary" or not equal_var_not_rejected or any_clt_borderline or fisher_f is None) and welch_res.get("status") == "ok":
        primary_name = "Welch's One-Way ANOVA (heteroscedasticity-robust)"
        p_method = "asymptotic_welch_f_distribution"
        lv_msg = (
            "prespecified mean_primary estimand policy using heteroscedasticity-robust Welch ANOVA"
            if estimand_policy == "mean_primary"
            else (
                "mild non-normality under CLT eligibility (n >= 50, |skew| <= 0.75)"
                if (any_clt_borderline and equal_var_not_rejected)
                else (
                    f"Levene's median test rejected equal variances (p={_fmt_p(levene_p)} < 0.05)"
                    if levene_p is not None
                    else "homoscedasticity diagnostic was unavailable"
                )
            )
        )
        why_selected = f"Multi-group design (k={k}) where {lv_msg}; selected Welch's One-Way ANOVA."
        stat_val = float(welch_res["f_stat"])
        df_rep = [int(welch_res["df1"]), float(welch_res["df2"])]
        p_val = float(welch_res["p_value"])
        eff_name = "eta_squared"
        eff_val = round(eta_sq, 6)
        eff_mag = _magnitude_eta_sq(eta_sq)
        ci_primary = eta_ci
        primary_valid_draws = n_valid_b
        use_nonparam_posthoc = False
        extra_omnibus_lims.append(
            "Welch effect-size note: Reported eta^2 = SS_between / SS_total is a pooled descriptive variance fraction accompanying heteroscedastic Welch F."
        )
    else:
        primary_name = "One-Way Fisher ANOVA"
        p_method = "asymptotic_fisher_f_distribution"
        why_selected = (
            f"Multi-group design (k={k}) where within-group normality and homoscedasticity were not rejected "
            f"(Levene p={_fmt_p(levene_p)} >= 0.05)."
        )
        stat_val = float(fisher_f)  # Guaranteed non-None by use_kruskal / Welch guards above!
        df_rep = [df_between, df_within]
        p_val = float(fisher_p)
        eff_name = "omega_squared"
        eff_val = round(omega_sq, 6)
        eff_mag = _magnitude_eta_sq(omega_sq)
        ci_primary = omega_ci
        primary_valid_draws = n_valid_b
        use_nonparam_posthoc = False

    posthoc_rows: list[dict[str, Any]] = []
    if include_posthoc:
        pairs = list(itertools.combinations(group_levels, 2))
        raw_welch_ps: list[float | None] = []
        raw_mwu_ps: list[float | None] = []

        for ga, gb in pairs:
            xa, xb = group_arrays[ga], group_arrays[gb]
            ca_const, cb_const = _is_effectively_constant(xa), _is_effectively_constant(xb)
            if ca_const and cb_const:
                wp = None
                w_stat_val = None
                mdiff, wdf, mci = float(np.mean(xa) - np.mean(xb)), None, [None, None]
            else:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", RuntimeWarning)
                    w_t = stats.ttest_ind(xa, xb, equal_var=False)
                mdiff, wdf, mci = _welch_satterthwaite_df_and_ci(xa, xb, equal_var=False)
                wp = float(w_t.pvalue) if math.isfinite(float(w_t.pvalue)) else None
                w_stat_val = round(float(w_t.statistic), 6) if math.isfinite(float(w_t.statistic)) else None

            mw = stats.mannwhitneyu(xa, xb, alternative="two-sided", method="auto")
            g_info = _hedges_g_and_ci(xa, xb)
            rb_info = _hodges_lehmann_and_rank_biserial(xa, xb, float(mw.statistic), seed=seed, n_boot=500)
            mp = float(mw.pvalue) if math.isfinite(float(mw.pvalue)) else None

            raw_welch_ps.append(wp)
            raw_mwu_ps.append(mp)

            sel_stat = float(mw.statistic) if use_nonparam_posthoc else w_stat_val
            sel_df = None if use_nonparam_posthoc else (round(wdf, 4) if wdf is not None else None)
            posthoc_rows.append(
                {
                    "group_a": ga,
                    "group_b": gb,
                    "n_a": len(xa),
                    "n_b": len(xb),
                    "primary_posthoc_method": "Pairwise Mann-Whitney U + Holm/BH" if use_nonparam_posthoc else "Pairwise Welch t + Holm/BH",
                    "selected_test_statistic_name": "U" if use_nonparam_posthoc else "Welch_t",
                    "selected_test_statistic": sel_stat,
                    "selected_df": sel_df,
                    "matched_contrast_estimand": "rank_biserial_r (with Hodges-Lehmann shift)" if use_nonparam_posthoc else "raw_mean_diff (Welch t CI; pooled Hedges' g companion)",
                    "ci_multiplicity_scope": "unadjusted_marginal_95_ci",
                    "welch_t": w_stat_val,
                    "welch_df": round(wdf, 4) if wdf is not None else None,
                    "welch_p_raw": wp,
                    "mann_whitney_u": float(mw.statistic),
                    "mann_whitney_p_raw": mp,
                    "mean_diff": round(mdiff, 6),
                    "mean_diff_marginal_ci_95": mci,
                    "hedges_g": g_info["hedges_g"],
                    "hedges_g_marginal_ci_95": g_info["ci_95"],
                    "hodges_lehmann_median_diff": rb_info["hodges_lehmann_median_diff"],
                    "hodges_lehmann_marginal_ci_95": rb_info["hodges_lehmann_ci_95"],
                    "rank_biserial_r": rb_info["rank_biserial_r"],
                    "rank_biserial_marginal_ci_95": rb_info["rank_biserial_ci_95"],
                    "rank_biserial_ci_boundary_degenerate": rb_info["rank_biserial_ci_boundary_degenerate"],
                }
            )

        primary_raw_ps = raw_mwu_ps if use_nonparam_posthoc else raw_welch_ps
        mult_summary = summarize_multiplicity_family(primary_raw_ps)
        holm_ps = mult_summary["holm"]
        bh_ps = mult_summary["bh_fdr"]
        bonf_ps = adjust_pvalues(primary_raw_ps, method="bonferroni")

        for idx, row in enumerate(posthoc_rows):
            row["within_feature_planned_m"] = mult_summary["planned_family_size_m"]
            row["within_feature_family_m"] = mult_summary["testable_family_size_m"]
            row["p_raw_selected"] = primary_raw_ps[idx]
            row["p_holm"] = holm_ps[idx]
            row["p_bh_fdr"] = bh_ps[idx]
            row["p_bonferroni"] = bonf_ps[idx]
            row["significant_holm_0_05"] = bool(holm_ps[idx] is not None and holm_ps[idx] < 0.05)
            row["significant_fdr_0_05"] = bool(bh_ps[idx] is not None and bh_ps[idx] < 0.05)

    omnibus_companions = {
        "fisher_anova_status": "ok" if fisher_f is not None else "unavailable_zero_within_group_variance",
        "fisher_anova_f": round(fisher_f, 6) if fisher_f is not None else None,
        "fisher_anova_p": fisher_p,
        "eta_squared": round(eta_sq, 6),
        "eta_squared_ci_95_bootstrap": eta_ci,
        "omega_squared": round(omega_sq, 6),
        "omega_squared_ci_95_bootstrap": omega_ci,
        "eta_omega_valid_draws": n_valid_b,
        "welch_anova": welch_res,
        "kruskal_wallis_h": round(kw_stat, 6),
        "kruskal_wallis_p": kw_p,
        "epsilon_squared": round(epsilon_sq, 6),
        "kruskal_eta_squared_h": round(eta_sq_h, 6),
        "epsilon_squared_ci_95_bootstrap": eps_ci,
        "epsilon_valid_draws": n_valid_r,
    }

    # Fast omnibus-only extreme-outlier sensitivity (`include_posthoc=False` skips redundant pairwise bootstraps!)
    omnibus_sensitivity: dict[str, Any] = {}
    if run_sensitivity and extreme_drop_row_indices:
        sub_trim = sub.drop(index=extreme_drop_row_indices)
        if all((sub_trim[group_col].astype(str) == gl).sum() >= 3 for gl in group_levels):
            trim_res = compare_independent_groups(
                sub_trim,
                group_col,
                target_col,
                unit=unit,
                study_design=study_design,
                estimand_policy=estimand_policy,
                include_posthoc=False,
                seed=seed,
                run_sensitivity=False,
            )
            if trim_res.get("status") == "ok":
                t_p, t_eff, t_ci = extract_frozen_group_procedure(trim_res, primary_name, eff_name)
                omnibus_sensitivity["extreme_outlier_trimmed_check"] = {
                    "exclusion_rule": "within_group_outside_3_0_IQR",
                    "procedure_frozen": primary_name,
                    "estimand_retested": eff_name,
                    "actual_extreme_outliers_excluded": len(extreme_drop_row_indices),
                    "excluded_row_indices": [int(i) if isinstance(i, (int, np.integer)) else str(i) for i in extreme_drop_row_indices],
                    "effect_full": eff_val,
                    "effect_trimmed": t_eff,
                    "effect_delta": round(float(t_eff) - float(eff_val), 6) if (t_eff is not None and eff_val is not None) else None,
                    "ci_95_full": ci_primary,
                    "ci_95_trimmed": t_ci,
                    "p_full": p_val,
                    "p_trimmed": t_p,
                    "conclusion_unchanged": ((t_p < 0.05) == (p_val < 0.05)) if (t_p is not None and p_val is not None) else None,
                }

    guard = build_interpretation_guardrail(
        test_name=primary_name,
        p_value=p_val,
        adjusted_p_value=None,
        effect_size_name=eff_name,
        effect_size_value=eff_val,
        effect_magnitude=eff_mag,
        ci_95=ci_primary,
        unit=unit,
        study_design=study_design,
        extra_limitations=extra_omnibus_lims,
    )

    return {
        "status": "ok",
        "design": "multi_independent_groups",
        "group_col": group_col,
        "target_col": target_col,
        "unit": unit,
        "groups": group_levels,
        "n_per_group": ns,
        "per_group_descriptives": per_group_stats,
        "assumption_checks": assumption_summary,
        "test_name": primary_name,
        "why_selected": why_selected,
        "statistic": round(stat_val, 6),
        "df": df_rep,
        "p_value": p_val,
        "exact_p_value": p_val,
        "p_value_method": p_method,
        "adjusted_p_value": None,
        "effect_size_name": eff_name,
        "effect_size_value": eff_val,
        "effect_magnitude": eff_mag,
        "ci_95": ci_primary,
        "ci_bootstrap_attempted_draws": boot_n,
        "ci_bootstrap_draws": primary_valid_draws,
        "ci_bootstrap_resampling_unit": "stratified_independent_groups",
        "ci_bootstrap_seed": seed,
        "omnibus_companions": omnibus_companions,
        "sensitivity_checks": omnibus_sensitivity,
        "posthoc_pairwise": posthoc_rows,
        **guard,
    }


def extract_frozen_group_procedure(
    gt_res: dict[str, Any],
    baseline_test_name: str,
    baseline_estimand: str,
) -> tuple[float | None, float | None, list[float | None]]:
    """Extract (p_value, effect_size, ci_95) for the EXACT frozen baseline procedure on an alternate grain."""
    if gt_res.get("status") != "ok":
        return None, None, [None, None]
    if gt_res.get("design") == "multi_independent_groups":
        oc = gt_res.get("omnibus_companions") or {}
        if "Kruskal-Wallis" in baseline_test_name or baseline_estimand == "epsilon_squared":
            return oc.get("kruskal_wallis_p"), oc.get("epsilon_squared"), oc.get("epsilon_squared_ci_95_bootstrap", [None, None])
        if "Welch" in baseline_test_name or baseline_estimand == "eta_squared":
            w = oc.get("welch_anova") or {}
            wp = w.get("p_value") if w.get("status") == "ok" else None
            return wp, (oc.get("eta_squared") if wp is not None else None), (oc.get("eta_squared_ci_95_bootstrap", [None, None]) if wp is not None else [None, None])
        fp = oc.get("fisher_anova_p")
        return fp, (oc.get("omega_squared") if fp is not None else None), (oc.get("omega_squared_ci_95_bootstrap", [None, None]) if fp is not None else [None, None])

    sc = gt_res.get("sensitivity_checks") or {}
    if "Mann-Whitney" in baseline_test_name or baseline_estimand == "rank_biserial_r":
        mw = sc.get("mann_whitney_reference") or {}
        return mw.get("p_value"), mw.get("rank_biserial_r"), mw.get("rank_biserial_ci_95", [None, None])
    if "Student" in baseline_test_name and "student_t_reference" in sc:
        st = sc["student_t_reference"]
        return st.get("p_value"), st.get("hedges_g"), st.get("hedges_g_ci_95", [None, None])
    wt = sc.get("welch_t_reference") or {}
    return wt.get("p_value"), wt.get("hedges_g"), wt.get("hedges_g_ci_95", [None, None])


def extract_frozen_assoc_procedure(
    as_res: dict[str, Any],
    baseline_estimand: str,
) -> tuple[float | None, float | None, list[float | None]]:
    """Extract (p_value, effect_size, ci_95) for the EXACT frozen correlation estimator on an alternate grain."""
    if as_res.get("status") != "ok":
        return None, None, [None, None]
    if baseline_estimand == "Pearson r":
        pr = as_res.get("pearson") or {}
        return pr.get("p_value"), pr.get("r"), pr.get("ci_95_fisher_z", [None, None])
    sp = as_res.get("spearman") or {}
    return sp.get("p_value"), sp.get("rho"), sp.get("ci_95_paired_bootstrap", [None, None])


# ---------------------------------------------------------------------------
# 2. Paired / Repeated Two-Condition Comparison
# ---------------------------------------------------------------------------

def _paired_rank_biserial(diffs: np.ndarray) -> float | None:
    nz = diffs[diffs != 0.0]
    if nz.size == 0:
        return None
    ranks = stats.rankdata(np.abs(nz))
    total = float(nz.size * (nz.size + 1) / 2.0)
    w_pos = float(np.sum(ranks[nz > 0.0]))
    w_neg = float(np.sum(ranks[nz < 0.0]))
    return (w_pos - w_neg) / total


def compare_paired_columns(
    df: pd.DataFrame,
    col_a: str,
    col_b: str,
    unit: str | None = None,
    seed: int = 42,
) -> dict[str, Any]:
    """Assumption-gated Paired t-test vs Wilcoxon signed-rank test with parameter-matched CIs."""
    sub = df[[col_a, col_b]].apply(pd.to_numeric, errors="coerce")
    n_initial = int(len(sub))
    valid = sub.dropna()
    valid = valid[np.isfinite(valid[col_a]) & np.isfinite(valid[col_b])]
    n = int(len(valid))
    if n < 3:
        return {"status": "insufficient_complete_pairs", "n_pairs": n, "n_initial": n_initial}

    xa = valid[col_a].to_numpy(dtype=float)
    xb = valid[col_b].to_numpy(dtype=float)
    diffs = xa - xb

    if bool(np.all(diffs == 0.0)):
        return {
            "status": "ok",
            "design": "paired_two_conditions",
            "columns": [col_a, col_b],
            "n_complete_pairs": n,
            "test_name": "Paired comparison (exact zero differences)",
            "why_selected": "All pairwise differences are identically 0.0.",
            "statistic": 0.0,
            "df": None,
            "p_value": 1.0,
            "exact_p_value": 1.0,
            "p_value_method": "exact_degenerate_zero_difference",
            "adjusted_p_value": None,
            "effect_size_name": "matched_pairs_rank_biserial_r",
            "effect_size_value": 0.0,
            "ci_95": [None, None],
        }

    norm_d = check_normality(diffs, seed=seed)
    out_d = detect_outliers(pd.Series(diffs))
    diffs_const = _is_effectively_constant(diffs)

    mean_d = float(np.mean(diffs))
    sd_d = 0.0 if diffs_const else float(np.std(diffs, ddof=1))
    se_d = sd_d / math.sqrt(n)
    med_d = float(np.median(diffs))

    if not diffs_const and sd_d > 0.0:
        pt_res = stats.ttest_rel(xa, xb)
        pt_stat: float | None = float(pt_res.statistic)
        pt_p: float | None = float(pt_res.pvalue)
        t_crit = float(stats.t.ppf(0.975, df=n - 1))
        mean_ci: list[float | None] = [round(mean_d - t_crit * se_d, 6), round(mean_d + t_crit * se_d, 6)]
        dz: float | None = mean_d / sd_d
        se_dz = math.sqrt(1.0 / n + (dz * dz) / (2.0 * n))
        dz_ci: list[float | None] = [round(dz - 1.959964 * se_dz, 6), round(dz + 1.959964 * se_dz, 6)]
    else:
        pt_stat, pt_p = None, None
        mean_ci = [None, None]
        dz, dz_ci = None, [None, None]

    wil_res = stats.wilcoxon(diffs, zero_method="wilcox", alternative="two-sided")
    r_rb_paired = _paired_rank_biserial(diffs) or 0.0

    rng = np.random.default_rng(seed)
    boot_draws = 1000
    b_diffs = rng.choice(diffs, size=(boot_draws, n), replace=True)
    boot_med = np.median(b_diffs, axis=1)
    med_ci = [round(float(np.percentile(boot_med, 2.5)), 6), round(float(np.percentile(boot_med, 97.5)), 6)] if not diffs_const else [None, None]

    boot_rrb: list[float] = []
    for row_d in b_diffs:
        rv = _paired_rank_biserial(row_d)
        if rv is not None:
            boot_rrb.append(rv)
    rrb_ci: list[float | None] = (
        [round(float(np.percentile(boot_rrb, 2.5)), 6), round(float(np.percentile(boot_rrb, 97.5)), 6)]
        if (len(boot_rrb) >= 30 and not diffs_const)
        else ([round(r_rb_paired, 6), round(r_rb_paired, 6)] if len(boot_rrb) >= 30 else [None, None])
    )

    if not diffs_const and norm_d["normality_not_rejected"] and n >= 15 and out_d["iqr_extreme_count"] == 0 and pt_stat is not None and pt_p is not None and dz is not None:
        primary_name = "Paired Student's t-test"
        p_method = "paired_student_t_distribution"
        why = "Pairwise differences did not reject Shapiro-Wilk normality and contained no extreme outliers."
        stat_val, df_val, p_val = pt_stat, n - 1, pt_p
        eff_name, eff_val, eff_mag, ci_p = "Cohen's d_z", round(dz, 6), _magnitude_hedges_g(dz), dz_ci
        extra_lims: list[str] = []
    else:
        primary_name = "Wilcoxon signed-rank test"
        p_method = "wilcoxon_signed_rank_scipy_auto"
        why = "Selected Wilcoxon signed-rank because pairwise differences rejected normality, had n < 15, had zero variance, or contained extreme outliers."
        stat_val, df_val, p_val = float(wil_res.statistic), None, float(wil_res.pvalue)
        eff_name, eff_val, eff_mag, ci_p = "matched_pairs_rank_biserial_r", round(r_rb_paired, 6), _magnitude_rank_biserial(r_rb_paired), rrb_ci
        extra_lims = [
            "Wilcoxon assumption note: Interpreting Wilcoxon signed-rank as a pseudo-median location test assumes symmetric pairwise differences."
        ]

    guard = build_interpretation_guardrail(
        test_name=primary_name,
        p_value=p_val,
        adjusted_p_value=None,
        effect_size_name=eff_name,
        effect_size_value=eff_val,
        effect_magnitude=eff_mag,
        ci_95=ci_p,
        unit=unit,
        extra_limitations=extra_lims,
    )
    return {
        "status": "ok",
        "design": "paired_two_conditions",
        "columns": [col_a, col_b],
        "unit": unit,
        "n_initial": n_initial,
        "n_complete_pairs": n,
        "n_valid": n,
        "n_missing_pairs_excluded": n_initial - n,
        "difference_normality": norm_d,
        "difference_outliers": out_d,
        "test_name": primary_name,
        "why_selected": why,
        "statistic": round(stat_val, 6),
        "df": df_val,
        "p_value": p_val,
        "exact_p_value": p_val,
        "p_value_method": p_method,
        "adjusted_p_value": None,
        "effect_size_name": eff_name,
        "effect_size_value": eff_val,
        "effect_magnitude": eff_mag,
        "ci_95": ci_p,
        "ci_bootstrap_valid_draws": len(boot_rrb),
        "mean_difference": round(mean_d, 6),
        "mean_difference_ci_95": mean_ci,
        "median_difference": round(med_d, 6),
        "median_difference_ci_95_bootstrap": med_ci,
        "companions": {
            "paired_t_stat": round(pt_stat, 6) if pt_stat is not None else None,
            "paired_t_p": pt_p,
            "cohens_dz": round(dz, 6) if dz is not None else None,
            "cohens_dz_ci_95": dz_ci,
            "wilcoxon_stat": float(wil_res.statistic),
            "wilcoxon_p": float(wil_res.pvalue),
            "matched_rank_biserial_r": round(r_rb_paired, 6),
            "matched_rank_biserial_ci_95_bootstrap": rrb_ci,
        },
        **guard,
    }


# ---------------------------------------------------------------------------
# 3. Continuous Bivariate Association & QR-OLS + CR1 Cluster + Log-Age Curvature
# ---------------------------------------------------------------------------

def analyze_bivariate_association(
    df: pd.DataFrame,
    x_col: str,
    y_col: str,
    x_unit: str | None = None,
    y_unit: str | None = None,
    prefer_spearman: bool = False,
    compute_bootstrap: bool = True,
    seed: int = 42,
    run_sensitivity: bool = True,
) -> dict[str, Any]:
    """Assumption-gated Pearson r vs Spearman rho (with paired bootstrap CI) & Kendall tau_b."""
    sub = df[[x_col, y_col]].apply(pd.to_numeric, errors="coerce")
    n_initial = int(len(sub))
    valid = sub.dropna()
    valid = valid[np.isfinite(valid[x_col]) & np.isfinite(valid[y_col])]
    n = int(len(valid))
    if n < 4:
        return {"status": "insufficient_observations", "x_col": x_col, "y_col": y_col, "n_valid": n}

    x = valid[x_col].to_numpy(dtype=float)
    y = valid[y_col].to_numpy(dtype=float)
    if _is_effectively_constant(x) or _is_effectively_constant(y):
        return {"status": "zero_variance_variable", "x_col": x_col, "y_col": y_col, "n_valid": n}

    norm_x = check_normality(x, seed=seed)
    norm_y = check_normality(y, seed=seed)
    out_x = detect_outliers(valid[x_col])
    out_y = detect_outliers(valid[y_col])

    pr_res = stats.pearsonr(x, y)
    pr_r, pr_p = float(pr_res.statistic), float(pr_res.pvalue)
    pr_ci = _fisher_z_ci(pr_r, n)

    sp_res = stats.spearmanr(x, y)
    sp_rho, sp_p = float(sp_res.statistic), float(sp_res.pvalue)

    boot_b = (600 if n <= 1200 else 350) if compute_bootstrap else 250
    rng = np.random.default_rng(seed)
    idx_mat = rng.integers(0, n, size=(boot_b, n))
    rx = stats.rankdata(x[idx_mat], axis=1)
    ry = stats.rankdata(y[idx_mat], axis=1)
    rx_c = rx - np.mean(rx, axis=1, keepdims=True)
    ry_c = ry - np.mean(ry, axis=1, keepdims=True)
    denom_sp = np.sqrt(np.sum(rx_c * rx_c, axis=1) * np.sum(ry_c * ry_c, axis=1))
    valid_sp = denom_sp > 0.0
    boot_rhos = np.sum(rx_c[valid_sp] * ry_c[valid_sp], axis=1) / denom_sp[valid_sp]
    sp_ci: list[float | None] = (
        [round(float(np.percentile(boot_rhos, 2.5)), 6), round(float(np.percentile(boot_rhos, 97.5)), 6)]
        if boot_rhos.size >= 30
        else [None, None]
    )

    kt_res = stats.kendalltau(x, y)
    kt_tau, kt_p = float(kt_res.statistic), float(kt_res.pvalue)

    nonlinearity_gap = abs(sp_rho - pr_r)
    has_extreme_outliers = (out_x["iqr_extreme_count"] + out_y["iqr_extreme_count"]) > 0
    both_norm_ok = norm_x["normality_not_rejected"] and norm_y["normality_not_rejected"]

    if not prefer_spearman and both_norm_ok and not has_extreme_outliers and nonlinearity_gap < 0.08:
        primary_name = "Pearson linear correlation (r)"
        p_method = "exact_beta_pearson_t_equivalent"
        why = "Neither marginal rejected Shapiro-Wilk normality, with no extreme outliers or linear-vs-rank discrepancy."
        eff_name, eff_val, p_val, ci_p = "Pearson r", round(pr_r, 6), pr_p, pr_ci
        df_val: int | None = n - 2
    else:
        primary_name = "Spearman rank correlation (rho)"
        p_method = "asymptotic_spearman_t_approximation"
        reasons: list[str] = []
        if prefer_spearman:
            reasons.append("task-standardized Spearman predictor family")
        if not both_norm_ok:
            reasons.append("non-normal marginal distribution(s)")
        if has_extreme_outliers:
            reasons.append("extreme outlier leverage")
        if nonlinearity_gap >= 0.08:
            reasons.append(f"linear-vs-rank discrepancy (|rho - r| = {nonlinearity_gap:.3f} >= 0.08)")
        why = f"Selected Spearman rank rho due to {', '.join(reasons)}; Pearson r and Kendall tau_b reported alongside."
        eff_name, eff_val, p_val, ci_p = "Spearman rho", round(sp_rho, 6), sp_p, sp_ci
        df_val = None

    sensitivity_assoc: dict[str, Any] = {}
    if run_sensitivity and has_extreme_outliers:
        qx1, qx3 = np.percentile(x, [25.0, 75.0])
        qy1, qy3 = np.percentile(y, [25.0, 75.0])
        iqrx, iqry = qx3 - qx1, qy3 - qy1
        keep_m = np.ones(n, dtype=bool)
        if iqrx > 0:
            keep_m &= (x >= qx1 - 3.0 * iqrx) & (x <= qx3 + 3.0 * iqrx)
        if iqry > 0:
            keep_m &= (y >= qy1 - 3.0 * iqry) & (y <= qy3 + 3.0 * iqry)
        n_excl = int(n - np.sum(keep_m))
        if n_excl > 0 and int(np.sum(keep_m)) >= 6:
            sub_trim = valid.iloc[np.where(keep_m)[0]]
            tr_a = analyze_bivariate_association(
                sub_trim,
                x_col,
                y_col,
                x_unit,
                y_unit,
                prefer_spearman=(eff_name == "Spearman rho"),
                compute_bootstrap=False,
                seed=seed,
                run_sensitivity=False,
            )
            if tr_a.get("status") == "ok":
                t_p, t_eff, t_ci = extract_frozen_assoc_procedure(tr_a, eff_name)
                sensitivity_assoc["extreme_outlier_trimmed_check"] = {
                    "exclusion_rule": "marginal_outside_3_0_IQR",
                    "procedure_frozen": primary_name,
                    "estimand_retested": eff_name,
                    "actual_extreme_outliers_excluded": n_excl,
                    "effect_full": eff_val,
                    "effect_trimmed": t_eff,
                    "effect_delta": round(float(t_eff) - float(eff_val), 6) if t_eff is not None else None,
                    "ci_95_full": ci_p,
                    "ci_95_trimmed": t_ci,
                    "p_full": p_val,
                    "p_trimmed": t_p,
                    "conclusion_unchanged": ((t_p < 0.05) == (p_val < 0.05)) if t_p is not None else None,
                }

    extra_lims: list[str] = []
    if nonlinearity_gap >= 0.08:
        extra_lims.append(
            f"Linear-vs-rank diagnostic discrepancy: Spearman rho ({sp_rho:.3f}) and Pearson r ({pr_r:.3f}) differ by {nonlinearity_gap:.3f} "
            "(inspect scatter plot for curvature or tail leverage)."
        )

    unit_combo = f"{x_col}[{x_unit or 'unspec'}] vs {y_col}[{y_unit or 'unspec'}]"
    guard = build_interpretation_guardrail(
        test_name=primary_name,
        p_value=p_val,
        adjusted_p_value=None,
        effect_size_name=eff_name,
        effect_size_value=eff_val,
        effect_magnitude=_magnitude_corr(eff_val),
        ci_95=ci_p,
        unit=unit_combo if (x_unit or y_unit) else None,
        extra_limitations=extra_lims,
    )

    return {
        "status": "ok",
        "design": "bivariate_continuous_association",
        "x_col": x_col,
        "y_col": y_col,
        "x_unit": x_unit,
        "y_unit": y_unit,
        "unit": unit_combo if (x_unit or y_unit) else None,
        "n_initial": n_initial,
        "n_valid": n,
        "n_missing_excluded": n_initial - n,
        "assumption_checks": {
            "x_normality": norm_x,
            "y_normality": norm_y,
            "x_extreme_outliers": out_x["iqr_extreme_count"],
            "y_extreme_outliers": out_y["iqr_extreme_count"],
            "nonlinearity_gap_abs_rho_minus_r": round(nonlinearity_gap, 6),
        },
        "test_name": primary_name,
        "why_selected": why,
        "statistic": eff_val,
        "df": df_val,
        "p_value": p_val,
        "exact_p_value": p_val,
        "p_value_method": p_method,
        "adjusted_p_value": None,
        "effect_size_name": eff_name,
        "effect_size_value": eff_val,
        "effect_magnitude": _magnitude_corr(eff_val),
        "ci_95": ci_p,
        "pearson": {"r": round(pr_r, 6), "r_squared": round(pr_r * pr_r, 6), "p_value": pr_p, "ci_95_fisher_z": pr_ci},
        "spearman": {
            "rho": round(sp_rho, 6),
            "p_value": sp_p,
            "ci_95_paired_bootstrap": sp_ci,
            "bootstrap_attempted_draws": boot_b,
            "bootstrap_valid_draws": int(boot_rhos.size),
            "bootstrap_resampling_unit": "paired_observation_rows",
            "bootstrap_seed": seed,
        },
        "kendall": {"tau_b": round(kt_tau, 6), "p_value": kt_p},
        "sensitivity_checks": sensitivity_assoc,
        **guard,
    }


def _compute_vifs(X_raw: np.ndarray, preds: list[str]) -> dict[str, float]:
    n, p = X_raw.shape
    vifs: dict[str, float] = {}
    if p == 1:
        vifs[preds[0]] = 1.0
    else:
        for j in range(p):
            xj = X_raw[:, j]
            X_others = np.column_stack([np.ones(n), np.delete(X_raw, j, axis=1)])
            bj, _, _, _ = np.linalg.lstsq(X_others, xj, rcond=None)
            rss_j = float(np.sum((xj - X_others @ bj) ** 2))
            tss_j = float(np.sum((xj - float(np.mean(xj))) ** 2))
            r2_j = 1.0 - rss_j / tss_j if tss_j > 0.0 else 0.0
            vifs[preds[j]] = round(1.0 / max(1e-12, 1.0 - r2_j), 4)
    return vifs


def fit_ols_regression_with_diagnostics(
    df: pd.DataFrame,
    target_col: str,
    predictor_cols: list[str],
    target_unit: str | None = None,
    unit_map: dict[str, str | None] | None = None,
    cluster_ids: pd.Series | np.ndarray | None = None,
    cluster_key_name: str | None = None,
    row_locator_map: list[dict[str, Any]] | None = None,
    boot_draws_override: int | None = None,
    seed: int = 42,
) -> dict[str, Any]:
    """QR-factorized OLS Multiple Regression with VIF, Koenker BP, HC3/HC1, CR1 cluster SEs & Cook's D."""
    umap = unit_map or {}
    cand_preds = [c for c in predictor_cols if c != target_col and c in df.columns]

    dropped_constant_preds: list[str] = []
    retained_preds: list[str] = []
    for c in cand_preds:
        s_c = pd.to_numeric(df[c], errors="coerce")
        s_c = s_c[np.isfinite(s_c)]
        if len(s_c) < 2 or _is_effectively_constant(s_c.to_numpy(dtype=float)):
            dropped_constant_preds.append(c)
        else:
            retained_preds.append(c)

    if not retained_preds:
        return {
            "status": "no_non_constant_predictors",
            "target_col": target_col,
            "dropped_constant_predictors": dropped_constant_preds,
        }

    cols = [target_col] + retained_preds
    sub = df[cols].apply(pd.to_numeric, errors="coerce")
    n_initial = int(len(sub))
    valid = sub.dropna()
    finite_mask = np.all(np.isfinite(valid.to_numpy(dtype=float)), axis=1)
    valid = valid.loc[finite_mask]
    complete_case_indices = [int(i) if isinstance(i, (int, np.integer)) else i for i in valid.index.tolist()]
    n = int(len(valid))

    preds = [c for c in retained_preds if not _is_effectively_constant(valid[c].to_numpy(dtype=float))]
    p = len(preds)

    if n <= p + 3 or p == 0:
        return {
            "status": "insufficient_degrees_of_freedom",
            "target_col": target_col,
            "n_valid": n,
            "n_predictors": p,
            "dropped_constant_predictors": dropped_constant_preds,
        }

    y = valid[target_col].to_numpy(dtype=float)
    if _is_effectively_constant(y):
        return {"status": "constant_target_outcome", "target_col": target_col, "n_valid": n}

    X_raw = valid[preds].to_numpy(dtype=float)
    X = np.column_stack([np.ones(n, dtype=float), X_raw])
    k_params = p + 1
    df_resid = n - k_params

    Q, R = np.linalg.qr(X, mode="reduced")
    diag_r = np.abs(np.diag(R))
    r_tol = max(n, k_params) * np.finfo(float).eps * float(np.max(diag_r))
    if np.any(diag_r <= r_tol):
        return {
            "status": "rank_deficient_collinear_design_matrix",
            "target_col": target_col,
            "predictors": preds,
            "detail": "Exact linear dependence among predictors detected by QR factorization.",
        }

    beta = np.linalg.solve(R, Q.T @ y)
    r_inv = np.linalg.solve(R, np.eye(k_params, dtype=float))
    xtx_inv = r_inv @ r_inv.T
    h_diag = np.sum(Q * Q, axis=1)

    y_hat = X @ beta
    resid = y - y_hat
    rss = float(np.sum(resid ** 2))
    tss = float(np.sum((y - float(np.mean(y))) ** 2))
    exact_noiseless_fit = rss <= 1e-24 * max(1e-300, tss)

    r2 = 1.0 - (rss / tss)
    adj_r2 = 1.0 - (1.0 - r2) * (n - 1.0) / max(1.0, df_resid)
    mse = 0.0 if exact_noiseless_fit else (rss / df_resid)
    rmse = 0.0 if exact_noiseless_fit else math.sqrt(max(0.0, rss / n))
    mae = 0.0 if exact_noiseless_fit else float(np.mean(np.abs(resid)))
    aic = round(float(n * math.log(max(1e-300, rss / n)) + 2.0 * k_params), 4) if not exact_noiseless_fit else None

    vifs = _compute_vifs(X_raw, preds)
    max_vif = max(vifs.values()) if vifs else 1.0
    sd_y = float(np.std(y, ddof=1))
    sd_x = np.std(X_raw, axis=0, ddof=1)
    near_unit_leverage_count = int(np.sum(h_diag >= 0.9999))

    rng = np.random.default_rng(seed)
    boot_b = boot_draws_override if boot_draws_override is not None else (350 if n <= 600 else 220)
    boot_adj_r2: list[float] = []
    if exact_noiseless_fit:
        adj_r2_ci: list[float | None] = [1.0, 1.0]
    else:
        for _ in range(boot_b):
            b_idx = rng.integers(0, n, size=n)
            Xb = X[b_idx]
            yb = y[b_idx]
            btss = float(np.sum((yb - float(np.mean(yb))) ** 2))
            if btss <= 0.0:
                continue
            bb, _, brank, _ = np.linalg.lstsq(Xb, yb, rcond=None)
            if brank < k_params:
                continue
            brss = float(np.sum((yb - Xb @ bb) ** 2))
            br2 = 1.0 - brss / btss
            boot_adj_r2.append(1.0 - (1.0 - br2) * (n - 1.0) / df_resid)
        adj_r2_ci = (
            [round(float(np.percentile(boot_adj_r2, 2.5)), 6), round(float(np.percentile(boot_adj_r2, 97.5)), 6)]
            if len(boot_adj_r2) >= 30
            else [None, None]
        )

    # Consistent, crash-proof exact-fit regression schema!
    if exact_noiseless_fit:
        names = ["(Intercept)"] + preds
        coef_exact: list[dict[str, Any]] = []
        for idx_c, cname in enumerate(names):
            b_val = float(beta[idx_c])
            std_b = round(b_val * float(sd_x[idx_c - 1]) / sd_y, 6) if (idx_c > 0 and sd_y > 0.0) else None
            slope_u = (target_unit or "unspecified") if idx_c == 0 else f"{target_unit or 'unspecified_y'} per {umap.get(cname) or 'unspecified_x'}"
            coef_exact.append(
                {
                    "term": cname,
                    "unit": slope_u,
                    "estimate": round(b_val, 6),
                    "se": 0.0,
                    "se_ols": 0.0,
                    "se_hc3": None,
                    "se_robust": 0.0,
                    "t_stat": None,
                    "p_value": None,
                    "p_holm": None,
                    "p_bh_fdr": None,
                    "ci_95": [None, None],
                    "standardized_beta_dimensionless": std_b,
                    "vif": vifs.get(cname),
                }
            )
        guard_ex = build_interpretation_guardrail(
            test_name="OLS Multiple Linear Regression (exact_fit_zero_residual_variance)",
            p_value=None,
            adjusted_p_value=None,
            effect_size_name="Adjusted R^2",
            effect_size_value=1.0,
            effect_magnitude=_magnitude_eta_sq(1.0),
            ci_95=[1.0, 1.0],
            unit=target_unit,
            extra_limitations=[
                "Exact noiseless algebraic fit: residual sum of squares is zero (RMSE = 0.0); parametric sampling standard errors, t-statistics, and F p-values are undefined/unavailable."
            ],
        )
        return {
            "status": "ok",
            "design": "multiple_linear_regression_exact_noiseless_fit",
            "test_name": "OLS Multiple Linear Regression (exact_fit_zero_residual_variance)",
            "why_selected": "QR-factorized OLS reached machine-precision zero residual sum of squares.",
            "in_sample_fit_metrics": True,
            "target_col": target_col,
            "target_unit": target_unit,
            "unit": target_unit,
            "predictors": preds,
            "dropped_constant_predictors": dropped_constant_preds,
            "n_initial": n_initial,
            "n_valid": n,
            "n_missing_excluded": n_initial - n,
            "df_model": p,
            "df_residual": df_resid,
            "df": [p, df_resid],
            "r_squared": 1.0,
            "adj_r_squared": 1.0,
            "effect_size_name": "Adjusted R^2",
            "effect_size_value": 1.0,
            "effect_magnitude": _magnitude_eta_sq(1.0),
            "ci_95": [1.0, 1.0],
            "statistic": None,
            "f_statistic": None,
            "p_value": None,
            "exact_p_value": None,
            "p_value_method": "unavailable_exact_noiseless_zero_residual_variance",
            "classical_ols_f_statistic": None,
            "classical_ols_f_p_value": None,
            "robust_hc3_wald_status": "unavailable_zero_residual_variance",
            "robust_hc3_wald_f_statistic": None,
            "robust_hc3_wald_p_value": None,
            "rmse": 0.0,
            "mae": 0.0,
            "aic": None,
            "se_inference_type": "exact_fit_zero_residual_variance",
            "assumption_checks": {
                "residual_normality_diagnostic": check_normality(resid, seed=seed),
                "residual_outliers": detect_outliers(pd.Series(resid, index=valid.index)),
                "koenker_breusch_pagan_lm": 0.0,
                "koenker_breusch_pagan_p": None,
                "breusch_pagan_p": None,
                "heteroscedasticity_present": False,
                "near_unit_leverage_count": near_unit_leverage_count,
                "max_vif": max_vif,
                "vif_by_predictor": vifs,
            },
            "influence_diagnostics": {
                "max_leverage_h_ii": round(float(np.max(h_diag)), 6),
                "high_leverage_count_gt_2k_over_n": int(np.sum(h_diag > (2.0 * k_params / n))),
                "max_cooks_d": 0.0,
                "influential_cooks_gt_4_over_n_count": 0,
                "top_influential_observations": [],
            },
            "coefficients": coef_exact,
            "_complete_case_indices": complete_case_indices,
            "_fitted_values": y_hat,
            "_residuals": resid,
            **guard_ex,
        }

    ms_model = max(0.0, (tss - rss) / p)
    classical_f = ms_model / mse
    classical_f_p = float(stats.f.sf(classical_f, p, df_resid))

    ols_cov = mse * xtx_inv
    ols_se = np.sqrt(np.maximum(0.0, np.diag(ols_cov)))

    hc3_estimable = near_unit_leverage_count == 0
    if hc3_estimable:
        meat_hc = (X.T * ((resid ** 2) / ((1.0 - h_diag) ** 2))) @ X
        robust_cov_label = "HC3_heteroscedasticity_robust"
    else:
        meat_hc = (float(n) / float(df_resid)) * ((X.T * (resid ** 2)) @ X)
        robust_cov_label = "HC1_heteroscedasticity_robust_due_to_unit_leverage"

    robust_cov = xtx_inv @ meat_hc @ xtx_inv
    robust_se = np.sqrt(np.maximum(0.0, np.diag(robust_cov)))

    # Optional Liang-Zeger CR1 Cluster-Robust Covariance (e.g., Concrete 7-ingredient formulation clusters!)
    cluster_se: np.ndarray | None = None
    cluster_cov: np.ndarray | None = None
    cluster_info: dict[str, Any] | None = None
    if cluster_ids is not None:
        c_series = pd.Series(cluster_ids, index=df.index).loc[valid.index]
        codes, uniques = pd.factorize(c_series, sort=False)
        G = int(len(uniques))
        if G >= 5 and np.all(codes >= 0):
            score_rows = X * resid[:, None]
            M_cl = np.zeros((G, k_params), dtype=float)
            np.add.at(M_cl, codes, score_rows)
            cr1_scale = (float(G) / float(G - 1)) * (float(n - 1) / float(max(1, df_resid)))
            meat_cr1 = cr1_scale * (M_cl.T @ M_cl)
            cluster_cov = xtx_inv @ meat_cr1 @ xtx_inv
            cluster_se = np.sqrt(np.maximum(0.0, np.diag(cluster_cov)))
            ratios = [
                float(cluster_se[j] / robust_se[j])
                for j in range(1, k_params)
                if robust_se[j] > 0.0
            ]
            cluster_info = {
                "status": "ok",
                "cluster_estimator": "CR1_Liang_Zeger_cluster_robust_t_G_minus_1",
                "cluster_key_name": cluster_key_name or "cluster_id",
                "n_clusters": G,
                "df_cluster": G - 1,
                "mean_cluster_size": round(float(n) / G, 3),
                "max_cluster_size": int(np.max(np.bincount(codes))),
                "max_slope_se_ratio_cr1_vs_hc3": round(max(ratios), 4) if ratios else 1.0,
            }

    beta_slopes = beta[1:]
    robust_slopes_cov = robust_cov[1:, 1:]
    try:
        wald_chi2 = float(beta_slopes.T @ np.linalg.solve(robust_slopes_cov, beta_slopes))
        if math.isfinite(wald_chi2) and wald_chi2 >= 0.0:
            robust_wald_f: float | None = wald_chi2 / p
            robust_wald_p: float | None = float(stats.f.sf(robust_wald_f, p, df_resid))
            robust_wald_status = "ok"
        else:
            robust_wald_f, robust_wald_p, robust_wald_status = None, None, "unavailable_nonfinite_wald"
    except np.linalg.LinAlgError:
        robust_wald_f, robust_wald_p, robust_wald_status = None, None, "unavailable_singular_robust_covariance"

    e2 = resid ** 2
    e2_hat = Q @ (Q.T @ e2)
    tss_e2 = float(np.sum((e2 - float(np.mean(e2))) ** 2))
    rss_e2 = float(np.sum((e2 - e2_hat) ** 2))
    r2_bp = max(0.0, 1.0 - rss_e2 / tss_e2) if tss_e2 > 0.0 else 0.0
    bp_lm = n * r2_bp
    bp_pval = float(stats.chi2.sf(bp_lm, df=p))
    heteroscedastic = bp_pval < 0.05

    resid_norm = check_normality(resid, seed=seed)
    resid_outliers = detect_outliers(pd.Series(resid, index=valid.index), row_locator_map=row_locator_map)

    # Leverage & Cook's Distance Influence Diagnostics
    safe_1_minus_h = np.maximum(1e-8, 1.0 - h_diag)
    cooks_d = np.where(
        h_diag < 0.9999,
        ((resid ** 2) / (k_params * mse)) * (h_diag / (safe_1_minus_h ** 2)),
        np.nan,
    )
    finite_cooks = np.where(np.isfinite(cooks_d), cooks_d, -1.0)
    top_inf_order = np.argsort(finite_cooks)[::-1][:10]
    top_influential: list[dict[str, Any]] = []
    for pos_inf in top_inf_order:
        if finite_cooks[pos_inf] < 0.0:
            continue
        c_idx_raw = complete_case_indices[pos_inf]
        loc_inf = (
            row_locator_map[c_idx_raw]
            if (row_locator_map is not None and isinstance(c_idx_raw, int) and 0 <= c_idx_raw < len(row_locator_map))
            else {"clean_row_index": c_idx_raw}
        )
        top_influential.append(
            {
                "clean_row_index": c_idx_raw,
                "source_locator": loc_inf,
                "fitted": round(float(y_hat[pos_inf]), 4),
                "residual": round(float(resid[pos_inf]), 4),
                "leverage_h_ii": round(float(h_diag[pos_inf]), 6),
                "cooks_d": round(float(cooks_d[pos_inf]), 6),
            }
        )

    influence_diagnostics = {
        "leverage_threshold_2k_over_n": round(2.0 * k_params / n, 6),
        "high_leverage_count_gt_2k_over_n": int(np.sum(h_diag > (2.0 * k_params / n))),
        "high_leverage_count_gt_3k_over_n": int(np.sum(h_diag > (3.0 * k_params / n))),
        "max_leverage_h_ii": round(float(np.max(h_diag)), 6),
        "cooks_d_threshold_4_over_n": round(4.0 / n, 6),
        "influential_cooks_gt_4_over_n_count": int(np.sum(finite_cooks > (4.0 / n))),
        "influential_cooks_gt_1_count": int(np.sum(finite_cooks > 1.0)),
        "max_cooks_d": round(float(np.max(finite_cooks)), 6) if np.any(finite_cooks >= 0.0) else None,
        "top_influential_observations": top_influential,
    }

    t_crit = float(stats.t.ppf(0.975, df=df_resid))
    t_crit_cl = float(stats.t.ppf(0.975, df=cluster_info["df_cluster"])) if cluster_info else None

    if heteroscedastic:
        use_se = robust_se
        se_type_used = robust_cov_label
        primary_f: float | None = robust_wald_f
        primary_p: float | None = robust_wald_p
        p_method = f"joint_{robust_cov_label}_wald_f" if robust_wald_f is not None else "unavailable_singular_robust_wald"
    else:
        use_se = ols_se
        se_type_used = "classical_OLS"
        primary_f = classical_f
        primary_p = classical_f_p
        p_method = "classical_homoscedastic_ols_f"

    coef_table: list[dict[str, Any]] = []
    names = ["(Intercept)"] + preds
    raw_coef_ps: list[float | None] = []

    for idx_c, cname in enumerate(names):
        b_val = float(beta[idx_c])
        se_val = float(use_se[idx_c])
        if se_val > 0.0:
            t_val: float | None = b_val / se_val
            p_c: float | None = float(2.0 * stats.t.sf(abs(t_val), df=df_resid))
            ci_c: list[float | None] = [round(b_val - t_crit * se_val, 6), round(b_val + t_crit * se_val, 6)]
        else:
            t_val, p_c, ci_c = None, None, [None, None]

        r_se_c = float(robust_se[idx_c])
        ci_hc3 = [round(b_val - t_crit * r_se_c, 6), round(b_val + t_crit * r_se_c, 6)] if r_se_c > 0.0 else [None, None]

        cl_fields: dict[str, Any] = {}
        if cluster_se is not None and cluster_info is not None and t_crit_cl is not None:
            cse = float(cluster_se[idx_c])
            if cse > 0.0:
                ct = b_val / cse
                cp = float(2.0 * stats.t.sf(abs(ct), df=cluster_info["df_cluster"]))
                cci: list[float | None] = [round(b_val - t_crit_cl * cse, 6), round(b_val + t_crit_cl * cse, 6)]
            else:
                ct, cp, cci = None, None, [None, None]
            cl_fields = {
                "se_cluster_cr1": round(cse, 6),
                "t_stat_cluster_cr1": round(ct, 6) if ct is not None else None,
                "p_value_cluster_cr1": cp,
                "ci_95_cluster_cr1": cci,
            }

        std_b = round(b_val * float(sd_x[idx_c - 1]) / sd_y, 6) if (idx_c > 0 and sd_y > 0.0) else None
        slope_unit = (target_unit or "unspecified") if idx_c == 0 else f"{target_unit or 'unspecified_y'} per {umap.get(cname) or 'unspecified_x'}"
        if idx_c > 0:
            raw_coef_ps.append(p_c)
        coef_table.append(
            {
                "term": cname,
                "unit": slope_unit,
                "estimate": round(b_val, 6),
                "se": round(se_val, 6),
                "se_ols": round(float(ols_se[idx_c]), 6),
                "se_hc3": round(r_se_c, 6) if hc3_estimable else None,
                "se_robust": round(r_se_c, 6),
                "ci_95_hc3_reference": ci_hc3 if hc3_estimable else None,
                "t_stat": round(t_val, 6) if t_val is not None else None,
                "p_value": p_c,
                "ci_95": ci_c,
                **cl_fields,
                "standardized_beta_dimensionless": std_b,
                "vif": vifs.get(cname),
            }
        )

    bh_coef = adjust_pvalues(raw_coef_ps, method="bh")
    holm_coef = adjust_pvalues(raw_coef_ps, method="holm")
    for j in range(p):
        coef_table[j + 1]["p_holm"] = holm_coef[j]
        coef_table[j + 1]["p_bh_fdr"] = bh_coef[j]

    extra_lims: list[str] = [
        "In-sample fit & observational support note: Reported R^2/RMSE measure in-sample fit; partial slopes are observational conditional estimates and holding other mixture components fixed can imply recipes outside observed compositional support."
    ]
    if dropped_constant_preds:
        extra_lims.append(f"Excluded zero-variance constant predictor(s) prior to complete-case filtering: {dropped_constant_preds}.")
    if heteroscedastic:
        if robust_wald_f is not None:
            extra_lims.append(
                f"Heteroscedasticity detected by studentized Koenker Breusch-Pagan test (n*R^2={bp_lm:.3f}, p={bp_pval:.4g} < 0.05); "
                f"independent-row reference inference uses {se_type_used}."
            )
        else:
            extra_lims.append(
                f"Heteroscedasticity detected (Koenker BP p={bp_pval:.4g}), and joint robust Wald F was unavailable ({robust_wald_status}); "
                f"individual slopes use {se_type_used} while classical homoscedastic F is reported separately."
            )
    if cluster_info:
        extra_lims.append(
            f"Shared-formulation dependence note: Row-level HC3 addresses heteroscedasticity under independent rows only; "
            f"CR1 cluster-robust SEs across G={cluster_info['n_clusters']} `{cluster_info['cluster_key_name']}` clusters "
            f"(max slope SE inflation vs HC3 = {cluster_info['max_slope_se_ratio_cr1_vs_hc3']}x) are provided alongside."
        )
    if near_unit_leverage_count > 0:
        extra_lims.append(
            f"High-leverage note: {near_unit_leverage_count} observation(s) had hat leverage h_ii >= 0.9999; switched uniformly to pure HC1 covariance across all observations."
        )
    if not resid_norm["normality_not_rejected"]:
        extra_lims.append(
            f"Fitted OLS residuals depart from Gaussian shape (diagnostic Shapiro-Wilk p={_fmt_p(resid_norm['shapiro_p'])}, skew={resid_norm['skewness']}); "
            "Gaussian individual prediction intervals should not be used."
        )
    if max_vif >= 5.0:
        high_vifs = {k: v for k, v in vifs.items() if v >= 5.0}
        extra_lims.append(
            f"Multicollinearity warning: predictors {high_vifs} exhibit VIF >= 5.0 (max VIF={max_vif:.2f}), "
            "making standardized-beta rankings sensitive to mixture reparameterization."
        )

    test_label = f"OLS Multiple Linear Regression ({se_type_used}" + (f" + {cluster_info['cluster_estimator']}" if cluster_info else "") + ")"
    guard = build_interpretation_guardrail(
        test_name=test_label,
        p_value=primary_p,
        adjusted_p_value=None,
        effect_size_name="Adjusted R^2",
        effect_size_value=round(adj_r2, 6),
        effect_magnitude=_magnitude_eta_sq(max(0.0, adj_r2)),
        ci_95=adj_r2_ci,
        unit=target_unit,
        extra_limitations=extra_lims,
    )

    return {
        "status": "ok",
        "design": "multiple_linear_regression",
        "test_name": test_label,
        "why_selected": f"QR-factorized multivariable linear model on {p} continuous predictors with {se_type_used} diagnostics.",
        "in_sample_fit_metrics": True,
        "target_col": target_col,
        "target_unit": target_unit,
        "unit": target_unit,
        "predictors": preds,
        "dropped_constant_predictors": dropped_constant_preds,
        "n_initial": n_initial,
        "n_valid": n,
        "n_missing_excluded": n_initial - n,
        "df_model": p,
        "df_residual": df_resid,
        "df": [p, df_resid],
        "r_squared": round(r2, 6),
        "adj_r_squared": round(adj_r2, 6),
        "effect_size_name": "Adjusted R^2",
        "effect_size_value": round(adj_r2, 6),
        "effect_magnitude": _magnitude_eta_sq(max(0.0, adj_r2)),
        "ci_95": adj_r2_ci,
        "ci_95_method": f"paired_row_bootstrap_{len(boot_adj_r2)}_of_{boot_b}_valid_draws",
        "statistic": round(primary_f, 6) if primary_f is not None else None,
        "f_statistic": round(primary_f, 6) if primary_f is not None else None,
        "p_value": primary_p,
        "exact_p_value": primary_p,
        "p_value_method": p_method,
        "classical_ols_f_statistic": round(classical_f, 6),
        "classical_ols_f_p_value": classical_f_p,
        "robust_hc3_wald_status": robust_wald_status,
        "robust_hc3_wald_f_statistic": round(robust_wald_f, 6) if robust_wald_f is not None else None,
        "robust_hc3_wald_p_value": robust_wald_p,
        "rmse": round(rmse, 6),
        "mae": round(mae, 6),
        "aic": aic,
        "se_inference_type": se_type_used,
        "cluster_inference": cluster_info,
        "assumption_checks": {
            "residual_normality_diagnostic": resid_norm,
            "residual_outliers": resid_outliers,
            "koenker_breusch_pagan_lm": round(bp_lm, 6),
            "koenker_breusch_pagan_p": bp_pval,
            "breusch_pagan_p": bp_pval,
            "heteroscedasticity_present": heteroscedastic,
            "near_unit_leverage_count": near_unit_leverage_count,
            "max_vif": max_vif,
            "vif_by_predictor": vifs,
        },
        "influence_diagnostics": influence_diagnostics,
        "coefficients": coef_table,
        "_complete_case_indices": complete_case_indices,
        "_fitted_values": y_hat,
        "_residuals": resid,
        **guard,
    }


def fit_age_curvature_companion(
    df: pd.DataFrame,
    raw_ols: dict[str, Any],
    age_col: str,
    ingredient_cols: list[str],
    cluster_ids: pd.Series | None = None,
    cluster_key_name: str | None = None,
    unit_map: dict[str, str | None] | None = None,
    row_locator_map: list[dict[str, Any]] | None = None,
    seed: int = 42,
) -> dict[str, Any]:
    """Compare raw-age OLS against prespecified `ln(age)` companion on the EXACT same complete rows & grouped folds."""
    if raw_ols.get("status") != "ok" or age_col not in raw_ols.get("predictors", []):
        return {"status": "not_applicable"}
    cc_idx = raw_ols.get("_complete_case_indices")
    if not cc_idx:
        return {"status": "missing_complete_case_mask"}

    sub_cc = df.loc[cc_idx].copy()
    age_vals = pd.to_numeric(sub_cc[age_col], errors="coerce").to_numpy(dtype=float)
    if len(age_vals) < 20:
        return {"status": "insufficient_complete_rows", "age_col": age_col}
    if not bool(np.all(np.isfinite(age_vals) & (age_vals > 0.0))):
        return {"status": "non_positive_age_values_present", "age_col": age_col}

    log_col = f"ln_{age_col}"
    sub_cc[log_col] = np.log(age_vals)
    target_col = raw_ols["target_col"]
    other_preds = [c for c in raw_ols["predictors"] if c != age_col]
    log_preds = other_preds + [log_col]

    umap_ext = dict(unit_map or {})
    age_unit = umap_ext.get(age_col) or "recorded age unit"
    umap_ext[log_col] = f"ln(age / 1 {age_unit})"
    cl_sub = cluster_ids.loc[cc_idx] if isinstance(cluster_ids, pd.Series) else None

    log_ols = fit_ols_regression_with_diagnostics(
        sub_cc,
        target_col=target_col,
        predictor_cols=log_preds,
        target_unit=raw_ols.get("target_unit"),
        unit_map=umap_ext,
        cluster_ids=cl_sub,
        cluster_key_name=cluster_key_name,
        row_locator_map=None,
        boot_draws_override=200,
        seed=seed,
    )
    if log_ols.get("status") != "ok":
        return {"status": f"log_age_fit_failed:{log_ols.get('status')}"}

    # Grouped 5-Fold Cross-Validation by 7-ingredient formulation key (keeping age variants together!)
    if cl_sub is not None:
        if cl_sub.isna().any():
            return {"status":"unresolved_cluster_ids","age_col":age_col}
        grp_codes, grp_uniques = pd.factorize(cl_sub, sort=False)
        n_groups = int(len(grp_uniques))
    else:
        grp_codes = np.arange(len(sub_cc))
        n_groups = len(sub_cc)

    if n_groups < 2:
        return {"status":"insufficient_cv_groups","n_groups":n_groups}
    k_folds = min(5, n_groups)
    rng = np.random.default_rng(seed)
    perm_groups = rng.permutation(n_groups)
    group_to_fold = np.empty(n_groups, dtype=int)
    for g_pos, g_id in enumerate(perm_groups):
        group_to_fold[g_id] = g_pos % k_folds
    row_folds = group_to_fold[grp_codes]

    y_vec = pd.to_numeric(sub_cc[target_col], errors="coerce").to_numpy(dtype=float)
    X_raw_age = np.column_stack([np.ones(len(sub_cc)), sub_cc[raw_ols["predictors"]].apply(pd.to_numeric).to_numpy(dtype=float)])
    X_log_age = np.column_stack([np.ones(len(sub_cc)), sub_cc[log_preds].apply(pd.to_numeric).to_numpy(dtype=float)])

    oof_raw = np.full(len(sub_cc), np.nan, dtype=float)
    oof_log = np.full(len(sub_cc), np.nan, dtype=float)
    fold_log = []
    for f_id in range(k_folds):
        val_m = row_folds == f_id
        trn_m = ~val_m
        meta = {"fold":f_id + 1,"n_train":int(trn_m.sum()),"n_validation":int(val_m.sum()),
                "n_clusters_held_out":len(set(grp_codes[val_m].tolist())),
                "cluster_overlap":len(set(grp_codes[trn_m].tolist()) & set(grp_codes[val_m].tolist()))}
        if np.sum(trn_m) <= X_raw_age.shape[1] + 2 or np.sum(val_m)==0 or meta["cluster_overlap"]:
            return {"status":"insufficient_or_overlapping_cv_fold", "problem_fold":meta}
        b_r, _, rank_r, _ = np.linalg.lstsq(X_raw_age[trn_m], y_vec[trn_m], rcond=None)
        b_l, _, rank_l, _ = np.linalg.lstsq(X_log_age[trn_m], y_vec[trn_m], rcond=None)
        if rank_r < X_raw_age.shape[1] or rank_l < X_log_age.shape[1]:
            return {"status":"unidentifiable_cv_fold","problem_fold":meta}
        oof_raw[val_m] = X_raw_age[val_m] @ b_r
        oof_log[val_m] = X_log_age[val_m] @ b_l
        meta["raw_rmse"] = float(np.sqrt(np.mean((y_vec[val_m]-oof_raw[val_m])**2)))
        meta["log_rmse"] = float(np.sqrt(np.mean((y_vec[val_m]-oof_log[val_m])**2)))
        fold_log.append(meta)
    if not np.all(np.isfinite(oof_raw) & np.isfinite(oof_log)):
        return {"status":"incomplete_out_of_fold_predictions"}

    tss_cv = float(np.sum((y_vec - float(np.mean(y_vec))) ** 2))
    cv_rmse_raw = float(np.sqrt(np.mean((y_vec - oof_raw) ** 2)))
    cv_rmse_log = float(np.sqrt(np.mean((y_vec - oof_log) ** 2)))
    cv_r2_raw = 1.0 - float(np.sum((y_vec - oof_raw) ** 2)) / max(1e-300, tss_cv)
    cv_r2_log = 1.0 - float(np.sum((y_vec - oof_log) ** 2)) / max(1e-300, tss_cv)

    # Supported curing-age contrast (7 -> 28 days when inside observed [min, max], else [Q25, Q75])
    min_age, max_age = float(np.min(age_vals)), float(np.max(age_vals))
    if min_age <= 7.0 and max_age >= 28.0 and age_unit.lower() in {"d","day","days","天","日"}:
        a_from, a_to = 7.0, 28.0
    else:
        q25_a, q75_a = np.percentile(age_vals, [25.0, 75.0])
        a_from,a_to=(float(q25_a),float(q75_a)) if q25_a<q75_a else (min_age,max_age)

    raw_age_coef = next(c for c in raw_ols["coefficients"] if c["term"] == age_col)
    log_age_coef = next(c for c in log_ols["coefficients"] if c["term"] == log_col)

    d_lin = a_to - a_from
    d_log = math.log(a_to) - math.log(a_from)

    def _scale_ci(ci_in: list[float | None] | None, mult: float) -> list[float | None]:
        if not ci_in or ci_in[0] is None or ci_in[1] is None:
            return [None, None]
        bounds = sorted([round(float(ci_in[0]) * mult, 4), round(float(ci_in[1]) * mult, 4)])
        return bounds

    raw_ci_pref,raw_label = _best_interval(raw_age_coef,raw_ols)
    log_ci_pref,log_label = _best_interval(log_age_coef,log_ols)
    contrast_block = {
        "age_unit":age_unit,"raw_interval_type":raw_label,"log_interval_type":log_label,
        "from_age": a_from,
        "to_age": a_to,
        "observed_age_support": [min_age, max_age],
        "within_observed_support": True,
        "target_unit": raw_ols.get("target_unit"),
        "raw_age_model_contrast": round(float(raw_age_coef["estimate"]) * d_lin, 4),
        "raw_age_contrast_ci_95_hc3": _scale_ci(raw_age_coef.get("ci_95_hc3_reference"), d_lin),
        "raw_age_contrast_ci_95_cluster_cr1": _scale_ci(raw_age_coef.get("ci_95_cluster_cr1"), d_lin),
        "raw_age_contrast_ci_95": _scale_ci(raw_ci_pref, d_lin),
        "log_age_model_contrast": round(float(log_age_coef["estimate"]) * d_log, 4),
        "log_age_contrast_ci_95_hc3": _scale_ci(log_age_coef.get("ci_95_hc3_reference"), d_log),
        "log_age_contrast_ci_95_cluster_cr1": _scale_ci(log_age_coef.get("ci_95_cluster_cr1"), d_log),
        "log_age_contrast_ci_95": _scale_ci(log_ci_pref, d_log),
    }

    log_fitted = log_ols.pop("_fitted_values", None)
    log_resids = log_ols.pop("_residuals", None)
    log_ols.pop("_complete_case_indices", None)

    return {
        "status": "ok",
        "age_col": age_col,
        "log_age_term": log_col,
        "n_complete_shared": int(len(sub_cc)),
        "same_complete_case_mask_verified": int(len(sub_cc)) == int(raw_ols["n_valid"]),
        "raw_age_formula": f"{target_col} ~ " + " + ".join(raw_ols["predictors"]),
        "log_age_formula": f"{target_col} ~ " + " + ".join(other_preds + [f"ln({age_col})"]),
        "raw_age_adj_r2": raw_ols["adj_r_squared"],
        "log_age_adj_r2": log_ols["adj_r_squared"],
        "delta_adj_r2": round(float(log_ols["adj_r_squared"]) - float(raw_ols["adj_r_squared"]), 6),
        "raw_age_rmse": raw_ols["rmse"],
        "log_age_rmse": log_ols["rmse"],
        "raw_age_aic": raw_ols.get("aic"),
        "log_age_aic": log_ols.get("aic"),
        "raw_age_koenker_bp_p": raw_ols["assumption_checks"]["koenker_breusch_pagan_p"],
        "log_age_koenker_bp_p": log_ols["assumption_checks"]["koenker_breusch_pagan_p"],
        "raw_age_residual_shapiro_p": raw_ols["assumption_checks"]["residual_normality_diagnostic"]["shapiro_p"],
        "log_age_residual_shapiro_p": log_ols["assumption_checks"]["residual_normality_diagnostic"]["shapiro_p"],
        "grouped_cv_fold_key": cluster_key_name or "observation_row",
        "grouped_cv_n_folds": k_folds,
        "grouped_cv_n_formulation_groups": n_groups,
        "identical_grouped_folds_verified": True,
        "out_of_fold_audit":fold_log,
        "n_age_levels":int(np.unique(age_vals).size),
        "shape_limit":("Two observed age levels cannot distinguish linear and log-age shapes."
                       if np.unique(age_vals).size==2 else
                       "Model contrasts are conditional associations within the age range; joint support is not guaranteed."),
        "grouped_cv_rmse_raw_age": round(cv_rmse_raw, 4),
        "grouped_cv_rmse_log_age": round(cv_rmse_log, 4),
        "grouped_cv_r2_raw_age": round(cv_r2_raw, 6),
        "grouped_cv_r2_log_age": round(cv_r2_log, 6),
        "supported_age_contrast": contrast_block,
        "log_age_companion_model": log_ols,
        "_age_values": age_vals,
        "_y_values": y_vec,
        "_log_fitted": log_fitted,
        "_log_residuals": log_resids,
    }


# ---------------------------------------------------------------------------
# 4. Categorical Contingency Table Analysis
# ---------------------------------------------------------------------------

def analyze_contingency_table(
    df: pd.DataFrame,
    row_col: str,
    col_col: str,
    seed: int = 42,
) -> dict[str, Any]:
    """Assumption-gated Chi-Square / Fixed-Margin Monte Carlo Permutation / Fisher Exact + Cramér's V."""
    sub = df[[row_col, col_col]].dropna()
    n = int(len(sub))
    if n < 4:
        return {"status": "insufficient_observations", "n_valid": n}

    ct = pd.crosstab(sub[row_col].astype(str), sub[col_col].astype(str))
    r_dim, c_dim = ct.shape
    if r_dim < 2 or c_dim < 2:
        return {"status": "degenerate_single_level_table", "shape": [r_dim, c_dim]}

    obs = ct.to_numpy(dtype=float)
    row_levels = [str(x) for x in ct.index.tolist()]
    col_levels = [str(x) for x in ct.columns.tolist()]
    chi2_stat, chi2_p, dof, expected = stats.chi2_contingency(obs, correction=False)
    min_exp = float(np.min(expected))
    pct_lt_5 = float(np.mean(expected < 5.0) * 100.0)

    k_min = min(r_dim - 1, c_dim - 1)
    cramers_v = math.sqrt(chi2_stat / (n * k_min)) if (n * k_min) > 0 else 0.0

    rng = np.random.default_rng(seed)
    flat_probs = (obs / n).ravel()
    boot_v: list[float] = []
    for _ in range(1000):
        b_counts = rng.multinomial(n, flat_probs).reshape(r_dim, c_dim)
        if np.all(b_counts.sum(axis=0) > 0) and np.all(b_counts.sum(axis=1) > 0):
            bc2, _, _, _ = stats.chi2_contingency(b_counts, correction=False)
            boot_v.append(math.sqrt(bc2 / (n * k_min)))
    v_ci: list[float | None] = (
        [round(float(np.percentile(boot_v, 2.5)), 6), round(float(np.percentile(boot_v, 97.5)), 6)]
        if len(boot_v) >= 30
        else [None, None]
    )

    odds_ratio_info: dict[str, Any] | None = None
    if r_dim == 2 and c_dim == 2:
        fe_sample_or, fe_p = stats.fisher_exact(obs, alternative="two-sided")
        a, b, c, d = obs[0, 0], obs[0, 1], obs[1, 0], obs[1, 1]
        zero_cell_adjusted = bool(min(a, b, c, d) == 0.0)
        ca, cb, cc, cd = (a + 0.5, b + 0.5, c + 0.5, d + 0.5) if zero_cell_adjusted else (a, b, c, d)
        woolf_or = (ca * cd) / (cb * cc)
        se_lor = math.sqrt(1.0 / ca + 1.0 / cb + 1.0 / cc + 1.0 / cd)
        or_ci = [round(math.exp(math.log(woolf_or) - 1.959964 * se_lor), 6), round(math.exp(math.log(woolf_or) + 1.959964 * se_lor), 6)]
        odds_ratio_info = {
            "sample_odds_ratio_unadjusted": None if math.isinf(float(fe_sample_or)) else round(float(fe_sample_or), 6),
            "fisher_exact_p": float(fe_p),
            "woolf_or_estimate": round(float(woolf_or), 6),
            "woolf_haldane_continuity_applied": zero_cell_adjusted,
            "woolf_asymptotic_or_ci_95": or_ci,
        }

    mc_perm_p: float | None = None
    if r_dim == 2 and c_dim == 2 and (min_exp < 5.0 or n < 40):
        primary_name = "Fisher's Exact Test (2x2)"
        p_method = "exact_hypergeometric_fisher_2x2"
        why = f"2x2 table has minimum expected cell count {min_exp:.2f} < 5 (or N={n} < 40); exact hypergeometric p-value avoids small-sample Chi-square distortion."
        p_val = odds_ratio_info["fisher_exact_p"] if odds_ratio_info else float(chi2_p)
        stat_val: float | None = odds_ratio_info["sample_odds_ratio_unadjusted"] if odds_ratio_info else round(float(chi2_stat), 6)
        df_val: int | None = None
    elif pct_lt_5 > 20.0 or min_exp < 1.0:
        row_codes = pd.Categorical(sub[row_col].astype(str), categories=row_levels).codes
        col_codes = pd.Categorical(sub[col_col].astype(str), categories=col_levels).codes.copy()
        n_perm = 4000
        ge_count = 0
        for _ in range(n_perm):
            shuf_c = rng.permutation(col_codes)
            perm_obs = np.bincount(row_codes * c_dim + shuf_c, minlength=r_dim * c_dim).reshape(r_dim, c_dim)
            perm_chi2 = float(np.sum(((perm_obs - expected) ** 2) / np.maximum(1e-15, expected)))
            if perm_chi2 >= chi2_stat - 1e-12:
                ge_count += 1
        mc_perm_p = (ge_count + 1.0) / (n_perm + 1.0)
        primary_name = f"Fixed-Margin Monte Carlo Permutation Chi-Square ({n_perm} draws)"
        p_method = "monte_carlo_fixed_margin_permutation_4000"
        why = (
            f"{r_dim}x{c_dim} sparse table has {pct_lt_5:.1f}% expected cells < 5 (min={min_exp:.2f}); "
            "switched from asymptotic Chi-square to fixed-margin permutation test."
        )
        p_val = mc_perm_p
        stat_val = round(float(chi2_stat), 6)
        df_val = None
    else:
        primary_name = "Pearson's Chi-Square Test of Independence"
        p_method = "asymptotic_chi2_independence"
        why = f"{r_dim}x{c_dim} contingency table with minimum expected cell count {min_exp:.2f} ({pct_lt_5:.1f}% cells < 5)."
        p_val = float(chi2_p)
        stat_val = round(float(chi2_stat), 6)
        df_val = int(dof)

    mag_v = "negligible" if cramers_v < 0.10 else ("small" if cramers_v < 0.30 else ("medium" if cramers_v < 0.50 else "large"))
    guard = build_interpretation_guardrail(
        test_name=primary_name,
        p_value=p_val,
        adjusted_p_value=None,
        effect_size_name="Cramér's V",
        effect_size_value=round(cramers_v, 6),
        effect_magnitude=f"{mag_v} conventional association band",
        ci_95=v_ci,
        unit="categorical_counts",
    )

    return {
        "status": "ok",
        "design": "contingency_table",
        "row_col": row_col,
        "col_col": col_col,
        "row_levels": row_levels,
        "col_levels": col_levels,
        "unit": "categorical_counts",
        "n_valid": n,
        "shape": [r_dim, c_dim],
        "observed_counts": ct.to_dict(),
        "expected_counts": np.round(expected, 4).tolist(),
        "assumption_checks": {
            "min_expected_cell_count": round(min_exp, 4),
            "pct_cells_expected_lt_5": round(pct_lt_5, 2),
        },
        "test_name": primary_name,
        "why_selected": why,
        "statistic": stat_val,
        "df": df_val,
        "p_value": p_val,
        "exact_p_value": p_val,
        "p_value_method": p_method,
        "adjusted_p_value": None,
        "effect_size_name": "Cramér's V",
        "effect_size_value": round(cramers_v, 6),
        "effect_magnitude": f"{mag_v} conventional association band",
        "ci_95": v_ci,
        "ci_bootstrap_attempted_draws": 1000,
        "ci_bootstrap_valid_draws": len(boot_v),
        "chi2_asymptotic_companion": {"chi2": round(float(chi2_stat), 6), "df": int(dof), "p_value": float(chi2_p)},
        "monte_carlo_permutation_p": mc_perm_p,
        "odds_ratio_2x2": odds_ratio_info,
        **guard,
    }


# ---------------------------------------------------------------------------
# 5. Publication-Grade Diagnostic Visualization (Dual PNG + Editable SVG)
# ---------------------------------------------------------------------------

def _configure_matplotlib_headless() -> Any:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.font_manager as fm
    import matplotlib.pyplot as plt

    available = {f.name for f in fm.fontManager.ttflist}
    for cjk in ("Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "WenQuanYi Zen Hei", "PingFang SC"):
        if cjk in available:
            plt.rcParams["font.sans-serif"] = [cjk, "DejaVu Sans"]
            break
    else:
        plt.rcParams["font.sans-serif"] = ["DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    return plt


def _safe_ascii_if_needed(label: str, has_cjk_font: bool) -> str:
    if has_cjk_font:
        return label
    if all(ord(ch) < 128 or ch in "μµ±²³°" for ch in label):
        return label
    return label.encode("ascii", errors="replace").decode("ascii")


def _save_dual_png_svg(fig: Any, png_path: Path) -> tuple[str, str]:
    svg_path = png_path.with_suffix(".svg")
    fig.savefig(png_path)
    fig.savefig(svg_path)
    return str(png_path), str(svg_path)


def generate_diagnostic_plots(
    df: pd.DataFrame,
    dataset_id: str,
    group_tests: list[dict[str, Any]],
    associations: list[dict[str, Any]],
    regression_res: dict[str, Any] | None,
    numeric_cols: list[str],
    unit_map: dict[str, str | None],
    figures_dir: Path,
    seed: int = 42,
    max_group_plots: int = 4,
    max_scatter_plots: int = 3,
) -> list[dict[str, Any]]:
    """Render Matplotlib 3.6–3.11+ PNG previews + editable SVG vector figures."""
    plt = _configure_matplotlib_headless()
    has_cjk = plt.rcParams["font.sans-serif"][0] != "DejaVu Sans"
    figures_dir.mkdir(parents=True, exist_ok=True)
    chart_records: list[dict[str, Any]] = []
    rng = np.random.default_rng(seed)
    palette = ["#2563EB", "#059669", "#D97706", "#DC2626", "#7C3AED", "#0D9488"]

    valid_gtests = [gt for gt in group_tests if gt.get("status") == "ok" and gt.get("exact_p_value") is not None]

    # 1a. Complete All-Feature Distribution Overview Grid for >= 3 features (covers 4-feature Iris & 13-feature Wine!)
    if len(valid_gtests) >= 3:
        try:
            gcol_main = valid_gtests[0]["group_col"]
            same_g_tests = [gt for gt in valid_gtests if gt["group_col"] == gcol_main][:16]
            n_panels = len(same_g_tests)
            ncols = 2 if n_panels <= 4 else min(4, n_panels)
            nrows = math.ceil(n_panels / ncols)
            fig, axes = plt.subplots(nrows, ncols, figsize=(4.2 * ncols, 3.2 * nrows), dpi=150)
            axes_flat = np.atleast_1d(axes).ravel()
            levels = same_g_tests[0]["groups"]
            positions = list(range(1, len(levels) + 1))

            for idx_p, gt in enumerate(same_g_tests):
                ax = axes_flat[idx_p]
                tcol = gt["target_col"]
                u = unit_map.get(tcol)
                sub = df[[gcol_main, tcol]].copy()
                sub[tcol] = pd.to_numeric(sub[tcol], errors="coerce")
                sub = sub.dropna()
                sub = sub[np.isfinite(sub[tcol])]
                arrays = [sub.loc[sub[gcol_main].astype(str) == lv, tcol].to_numpy(dtype=float) for lv in levels]
                bp = ax.boxplot(arrays, positions=positions, patch_artist=True, widths=0.5, showfliers=False)
                for idx_b, patch in enumerate(bp["boxes"]):
                    patch.set_facecolor(palette[idx_b % len(palette)])
                    patch.set_alpha(0.30)
                    patch.set_edgecolor(palette[idx_b % len(palette)])
                for idx_g, arr in enumerate(arrays, start=1):
                    if len(arr) > 0:
                        jit = rng.uniform(-0.13, 0.13, size=len(arr))
                        ax.scatter(
                            np.full(len(arr), idx_g) + jit,
                            arr,
                            s=9 if len(arr) <= 80 else 6,
                            alpha=0.48,
                            color=palette[(idx_g - 1) % len(palette)],
                            edgecolors="none",
                        )
                        ax.scatter([idx_g], [float(np.mean(arr))], marker="D", s=24, color="#111827", zorder=4)
                ax.set_xticks(positions)
                ax.set_xticklabels(
                    [_safe_ascii_if_needed(f"{lv}\n(n={len(a)})", has_cjk) for lv, a in zip(levels, arrays)],
                    fontsize=8,
                )
                u_lbl = f" ({u})" if u else " [unit unspec]"
                ax.set_title(
                    _safe_ascii_if_needed(
                        f"{tcol}{u_lbl}\n{gt['effect_size_name']}={gt['effect_size_value']}, BH-FDR p={_fmt_p(gt.get('adjusted_p_value') or gt['exact_p_value'])}",
                        has_cjk,
                    ),
                    fontsize=8.3,
                )
                ax.grid(axis="y", linestyle="--", alpha=0.3)

            for extra_i in range(n_panels, len(axes_flat)):
                axes_flat[extra_i].axis("off")

            fig.suptitle(
                _safe_ascii_if_needed(
                    f"Complete {n_panels}-Feature Raw-Scale Distribution Overview by {gcol_main} (Box=Median/IQR, Diamond=Mean)",
                    has_cjk,
                ),
                fontsize=10.5,
            )
            fig.tight_layout()
            fpath = figures_dir / f"all_features_grid_{dataset_id}_by_{gcol_main}.png".replace("/", "_").replace(" ", "_")
            png_s, svg_s = _save_dual_png_svg(fig, fpath)
            plt.close(fig)
            chart_records.append(
                {
                    "chart_type": f"Multi-Feature Faceted Distribution Overview Grid ({n_panels} features, PNG+SVG)",
                    "selection_scope": "complete_task_feature_coverage",
                    "figure_path": png_s,
                    "vector_figure_path": svg_s,
                    "relative_png": f"figures/{Path(png_s).name}",
                    "relative_svg": f"figures/{Path(svg_s).name}",
                    "variables": [gcol_main] + [gt["target_col"] for gt in same_g_tests],
                    "why_selected": f"Provides separate raw-unit axes across all {n_panels} features (preventing 1,000-fold scale distortion) with sample sizes (n), medians/IQRs, means, and BH-FDR p-values.",
                    "rejected_alternatives": "Rejected single shared-axis plot (crushes small-magnitude traits) and bare-mean bar charts.",
                }
            )
        except Exception as fig_exc:
            plt.close("all")
            chart_records.append({"chart_type": "facet_grid_plot_failed", "error": f"{type(fig_exc).__name__}: {fig_exc}"})

    # 1b. Dimensionless Pairwise Contrast Interval Forest Plot for Multi-Group Tasks (Iris 12 / Wine 39 contrasts!)
    multi_posthoc_gtests = [gt for gt in valid_gtests if gt.get("posthoc_pairwise")]
    if multi_posthoc_gtests:
        try:
            gcol_c = multi_posthoc_gtests[0]["group_col"]
            same_c_tests = [gt for gt in multi_posthoc_gtests if gt["group_col"] == gcol_c][:15]
            ordered_c = sorted(same_c_tests, key=_common_group_ranking_metric, reverse=True)
            pair_labels = [f"{ph['group_a']} vs {ph['group_b']} (n={ph['n_a']},{ph['n_b']})" for ph in ordered_c[0]["posthoc_pairwise"]]
            n_pairs = len(pair_labels)
            n_feats = len(ordered_c)

            fig_h = max(4.2, 0.44 * n_feats + 1.8)
            fig, axes_c = plt.subplots(1, n_pairs, figsize=(4.2 * n_pairs, fig_h), sharey=True, dpi=150)
            axes_c_list = list(np.atleast_1d(axes_c).ravel())
            y_pos = np.arange(n_feats)
            feat_names = [_safe_ascii_if_needed(gt["target_col"], has_cjk) for gt in ordered_c]

            for p_idx in range(n_pairs):
                ax = axes_c_list[p_idx]
                ax.axvline(0.0, color="#6B7280", linestyle="--", linewidth=1.1)
                for f_idx, gt in enumerate(ordered_c):
                    if p_idx >= len(gt["posthoc_pairwise"]):
                        continue
                    ph = gt["posthoc_pairwise"][p_idx]
                    g_val = ph.get("hedges_g")
                    g_ci = ph.get("hedges_g_marginal_ci_95") or [None, None]
                    sig_glob = (ph.get("p_holm_all_contrasts") if ph.get("p_holm_all_contrasts") is not None else ph.get("p_holm"))
                    is_sig = sig_glob is not None and float(sig_glob) < 0.05
                    col_pt = palette[p_idx % len(palette)] if is_sig else "#9CA3AF"
                    if g_val is not None:
                        if g_ci[0] is not None and g_ci[1] is not None:
                            ax.plot([g_ci[0], g_ci[1]], [f_idx, f_idx], color=col_pt, linewidth=1.8, alpha=0.85)
                        ax.scatter([g_val], [f_idx], color=col_pt, s=34, zorder=4)
                ax.set_title(_safe_ascii_if_needed(pair_labels[p_idx], has_cjk), fontsize=9)
                ax.set_xlabel("Hedges' g (Marginal 95% CI)", fontsize=8.5)
                ax.grid(axis="x", linestyle=":", alpha=0.35)
                if p_idx == 0:
                    ax.set_yticks(y_pos)
                    ax.set_yticklabels(feat_names, fontsize=8.5)
                    ax.invert_yaxis()

            scope_note = "Colored = Holm p < 0.05 (global family)" if ordered_c[0]["posthoc_pairwise"][0].get("p_holm_all_contrasts") is not None else "Colored = Within-feature Holm p < 0.05"
            fig.suptitle(
                _safe_ascii_if_needed(f"Dimensionless Pairwise Contrast Forest Plot Across {n_feats} Features ({scope_note})", has_cjk),
                fontsize=10.2,
            )
            fig.tight_layout()
            fpath = figures_dir / f"pairwise_contrasts_forest_{dataset_id}_by_{gcol_c}.png".replace("/", "_").replace(" ", "_")
            png_s, svg_s = _save_dual_png_svg(fig, fpath)
            plt.close(fig)
            chart_records.append(
                {
                    "chart_type": f"Dimensionless Pairwise Contrast Forest Plot ({n_feats} features x {n_pairs} pairs, PNG+SVG)",
                    "selection_scope": "all_pairwise_contrast_intervals",
                    "figure_path": png_s,
                    "vector_figure_path": svg_s,
                    "relative_png": f"figures/{Path(png_s).name}",
                    "relative_svg": f"figures/{Path(svg_s).name}",
                    "variables": [gcol_c] + [gt["target_col"] for gt in ordered_c],
                    "why_selected": "Places all pairwise contrasts onto a common dimensionless standardized effect scale (Hedges' g with marginal 95% CIs and Holm significance coding), allowing direct visual comparison across features with 1,000-fold raw unit differences.",
                    "rejected_alternatives": "Rejected raw-difference forest plot on shared axis, where high-magnitude variables obscure low-magnitude variables.",
                }
            )
        except Exception as fig_exc:
            plt.close("all")
            chart_records.append({"chart_type": "contrast_forest_plot_failed", "error": f"{type(fig_exc).__name__}: {fig_exc}"})

    # 1c. Detailed Individual Group Comparison + Within-Group Standardized Q-Q Panels (ranked on common estimand!)
    ranked_gtests = sorted(valid_gtests, key=_common_group_ranking_metric, reverse=True)
    for gt in ranked_gtests[:max_group_plots]:
        try:
            gcol = gt["group_col"]
            tcol = gt["target_col"]
            u = unit_map.get(tcol)
            sub = df[[gcol, tcol]].copy()
            sub[tcol] = pd.to_numeric(sub[tcol], errors="coerce")
            sub = sub.dropna()
            sub = sub[np.isfinite(sub[tcol])]
            if sub.empty:
                continue

            levels = gt["groups"]
            arrays = [sub.loc[sub[gcol].astype(str) == lv, tcol].to_numpy(dtype=float) for lv in levels]

            fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.6, 4.6), dpi=150)
            positions = list(range(1, len(levels) + 1))
            bp = ax1.boxplot(arrays, positions=positions, patch_artist=True, widths=0.48, showfliers=False)
            ax1.set_xticks(positions)
            ax1.set_xticklabels([_safe_ascii_if_needed(f"{lv}\n(n={len(a)})", has_cjk) for lv, a in zip(levels, arrays)])

            for idx_b, patch in enumerate(bp["boxes"]):
                patch.set_facecolor(palette[idx_b % len(palette)])
                patch.set_alpha(0.28)
                patch.set_edgecolor(palette[idx_b % len(palette)])
                patch.set_linewidth(1.4)

            for idx_g, (lv, arr) in enumerate(zip(levels, arrays), start=1):
                col_g = palette[(idx_g - 1) % len(palette)]
                jitter = rng.uniform(-0.14, 0.14, size=len(arr))
                ax1.scatter(
                    np.full(len(arr), idx_g) + jitter,
                    arr,
                    s=16 if len(arr) <= 150 else 8,
                    alpha=0.55,
                    color=col_g,
                    edgecolors="none",
                    zorder=3,
                )
                ax1.scatter([idx_g], [float(np.mean(arr))], marker="D", s=42, color="#111827", zorder=4, label="Mean" if idx_g == 1 else None)

                # Within-group standardized Q-Q points (decouples heteroscedasticity from non-Gaussian shape!)
                if len(arr) >= 3 and not _is_effectively_constant(arr):
                    z_g = (arr - float(np.mean(arr))) / float(np.std(arr, ddof=1))
                    osm, osr = stats.probplot(z_g, dist="norm", fit=False)
                    sw_p_g = gt["per_group_descriptives"][lv]["normality"].get("shapiro_p")
                    ax2.scatter(
                        osm,
                        osr,
                        s=16,
                        alpha=0.65,
                        color=col_g,
                        label=_safe_ascii_if_needed(f"{lv} (SW p={_fmt_p(sw_p_g)})", has_cjk),
                    )

            ax2.plot([-3.2, 3.2], [-3.2, 3.2], color="#DC2626", linestyle="--", linewidth=1.2, label="N(0,1) reference")
            ax2.set_xlabel("Theoretical Standard Normal Quantiles")
            ax2.set_ylabel("Within-Group Standardized z-Residuals")
            ax2.set_title("Per-Group Scale-Adjusted Normal Q-Q", fontsize=9.5)
            ax2.grid(True, linestyle="--", alpha=0.35)
            ax2.legend(loc="upper left", fontsize=7.8)

            ylabel = f"{tcol} ({u})" if u else f"{tcol} [unit undocumented]"
            ax1.set_ylabel(_safe_ascii_if_needed(ylabel, has_cjk), fontsize=10)
            ax1.set_title(
                _safe_ascii_if_needed(
                    f"{tcol} by {gcol}\n{gt['test_name']}: p={_fmt_p(gt['exact_p_value'])}, {gt['effect_size_name']}={gt['effect_size_value']}",
                    has_cjk,
                ),
                fontsize=9.3,
            )
            ax1.grid(axis="y", linestyle="--", alpha=0.35)
            ax1.legend(loc="upper right", fontsize=8)

            fig.tight_layout()
            safe_name = f"group_{dataset_id}_{tcol}_by_{gcol}.png".replace("/", "_").replace(" ", "_")
            fpath = figures_dir / safe_name
            png_s, svg_s = _save_dual_png_svg(fig, fpath)
            plt.close(fig)

            chart_records.append(
                {
                    "chart_type": "Boxplot + Jittered Observations + Mean Diamond + Per-Group Standardized Normal Q-Q (PNG+SVG)",
                    "selection_scope": "detailed_group_and_normality_diagnostic",
                    "figure_path": png_s,
                    "vector_figure_path": svg_s,
                    "relative_png": f"figures/{Path(png_s).name}",
                    "relative_svg": f"figures/{Path(svg_s).name}",
                    "variables": [gcol, tcol],
                    "why_selected": (
                        "Displays median/IQR, raw points, group n, parametric means, units, and per-group standardized z-residual Q-Q "
                        "(preventing heteroscedastic group spreads from masquerading as non-normality)."
                    ),
                    "rejected_alternatives": "Rejected pooled unscaled Q-Q (conflates unequal variance with non-Gaussian shape) and bare-mean bar charts.",
                }
            )
        except Exception as fig_exc:
            plt.close("all")
            chart_records.append({"chart_type": "group_plot_failed", "error": f"{type(fig_exc).__name__}: {fig_exc}"})

    # 2a. Concrete / Age-Curvature Response & Residual Comparison Plot (Raw-Age vs ln(Age) Companion!)
    curv_comp = (regression_res or {}).get("age_curvature_companion")
    if (
        regression_res
        and regression_res.get("status") == "ok"
        and "_residuals" in regression_res
        and isinstance(curv_comp, dict)
        and curv_comp.get("status") == "ok"
        and curv_comp.get("_age_values") is not None
        and curv_comp.get("_log_residuals") is not None
    ):
        try:
            age_v = np.asarray(curv_comp["_age_values"], dtype=float)
            y_v = np.asarray(curv_comp["_y_values"], dtype=float)
            raw_res = np.asarray(regression_res["_residuals"], dtype=float)
            log_res = np.asarray(curv_comp["_log_residuals"], dtype=float)
            age_col = curv_comp["age_col"]
            tcol = regression_res["target_col"]
            yu = regression_res.get("target_unit") or "unit unspecified"
            au = unit_map.get(age_col) or "unit unspecified"
            ac_b = curv_comp["supported_age_contrast"]

            fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.0, 4.7), dpi=150)
            ax1.scatter(age_v, y_v, s=11, alpha=0.35, color="#64748B", edgecolors="none", label=f"Specimens (N={len(age_v)})")

            xs = np.linspace(float(np.min(age_v)), float(np.max(age_v)), 200)
            lin_b = np.polyfit(age_v, y_v, 1)
            log_b = np.polyfit(np.log(age_v), y_v, 1)
            ax1.plot(xs, lin_b[0] * xs + lin_b[1], color="#DC2626", linestyle="--", linewidth=1.8, label=f"Marginal linear {age_col}")
            ax1.plot(xs, log_b[0] * np.log(xs) + log_b[1], color="#059669", linewidth=2.1, label=f"Marginal ln({age_col}) curve")
            ax1.axvspan(ac_b["from_age"], ac_b["to_age"], color="#FEF3C7", alpha=0.35, label=f"{ac_b['from_age']:.0f}->{ac_b['to_age']:.0f} {au} ({ac_b['log_age_model_contrast']:+.1f} {yu} adjusted)")
            ax1.set_xlabel(_safe_ascii_if_needed(f"{age_col} ({au})", has_cjk))
            ax1.set_ylabel(_safe_ascii_if_needed(f"{tcol} ({yu})", has_cjk))
            ax1.set_title(
                _safe_ascii_if_needed(
                    f"Curing-Age Response Curvature (Adj R^2: {curv_comp['raw_age_adj_r2']:.3f} -> {curv_comp['log_age_adj_r2']:.3f})",
                    has_cjk,
                ),
                fontsize=9.4,
            )
            ax1.grid(True, linestyle="--", alpha=0.35)
            ax1.legend(loc="lower right", fontsize=7.8)

            uniq_ages = np.unique(age_v)
            if len(uniq_ages) >= 4:
                raw_meds = [float(np.median(raw_res[age_v == a])) for a in uniq_ages]
                log_meds = [float(np.median(log_res[age_v == a])) for a in uniq_ages]
                ax2.plot(uniq_ages, raw_meds, marker="s", linestyle="--", color="#DC2626", linewidth=1.7, label=f"Raw-age OLS median resid (CV RMSE={curv_comp['grouped_cv_rmse_raw_age']:.2f})")
                ax2.plot(uniq_ages, log_meds, marker="o", color="#059669", linewidth=1.9, label=f"ln(age) OLS median resid (CV RMSE={curv_comp['grouped_cv_rmse_log_age']:.2f})")
            ax2.scatter(age_v, log_res, s=9, alpha=0.25, color="#10B981", edgecolors="none")
            ax2.axhline(0.0, color="#111827", linestyle=":", linewidth=1.2)
            ax2.set_xscale("log")
            ax2.set_xlabel(_safe_ascii_if_needed(f"{age_col} ({au}, log scale)", has_cjk))
            ax2.set_ylabel(_safe_ascii_if_needed(f"Multivariable OLS Residual ({yu})", has_cjk))
            ax2.set_title("Residual Bias Across Curing Age: Linear Age vs ln(Age) Companion", fontsize=9.4)
            ax2.grid(True, linestyle="--", alpha=0.35)
            ax2.legend(loc="best", fontsize=7.8)

            fig.tight_layout()
            fpath = figures_dir / f"age_curvature_comparison_{dataset_id}_{tcol}.png".replace("/", "_").replace(" ", "_")
            png_s, svg_s = _save_dual_png_svg(fig, fpath)
            plt.close(fig)
            chart_records.append(
                {
                    "chart_type": "Age-Response Curvature Curve + Linear-vs-Log(Age) Multivariable Residual Comparison (PNG+SVG)",
                    "selection_scope": "curvature_and_model_specification_diagnostic",
                    "figure_path": png_s,
                    "vector_figure_path": svg_s,
                    "relative_png": f"figures/{Path(png_s).name}",
                    "relative_svg": f"figures/{Path(svg_s).name}",
                    "variables": [age_col, tcol],
                    "why_selected": "Compares marginal age trends and adjusted residuals on identical rows. The highlighted range marks the model contrast. Neither curve establishes causality.",
                    "rejected_alternatives": "Rejected linear-only partial line without residual-by-age misspecification check.",
                }
            )
        except Exception as fig_exc:
            plt.close("all")
            chart_records.append({"chart_type": "age_curvature_plot_failed", "error": f"{type(fig_exc).__name__}: {fig_exc}"})

    # 2b. Multiple Regression Residuals-vs-Fitted + Residual Normal Q-Q Plot
    if regression_res and regression_res.get("status") == "ok" and "_fitted_values" in regression_res:
        try:
            y_hat = np.asarray(regression_res["_fitted_values"], dtype=float)
            resid = np.asarray(regression_res["_residuals"], dtype=float)
            tcol = regression_res["target_col"]
            u = regression_res.get("target_unit")
            bp_p = regression_res.get("assumption_checks", {}).get("koenker_breusch_pagan_p")

            fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.2, 4.5), dpi=150)
            ax1.scatter(y_hat, resid, s=14, alpha=0.5, color="#2563EB", edgecolors="none")
            ax1.axhline(0.0, color="#DC2626", linestyle="--", linewidth=1.3)
            ax1.set_xlabel(_safe_ascii_if_needed(f"Fitted {tcol}" + (f" ({u})" if u else ""), has_cjk))
            ax1.set_ylabel("OLS Residuals")
            ax1.set_title(
                f"Residuals vs Fitted (In-sample Adj R^2={regression_res['adj_r_squared']:.3f}, Koenker BP p={_fmt_p(bp_p)})",
                fontsize=9.5,
            )
            ax1.grid(True, linestyle="--", alpha=0.35)

            stats.probplot(resid, dist="norm", plot=ax2)
            ax2.set_title("Regression Residual Normal Q-Q Plot", fontsize=9.5)
            ax2.grid(True, linestyle="--", alpha=0.35)

            fig.tight_layout()
            fpath = figures_dir / f"regression_diagnostics_{dataset_id}_{tcol}.png".replace("/", "_").replace(" ", "_")
            png_s, svg_s = _save_dual_png_svg(fig, fpath)
            plt.close(fig)
            chart_records.append(
                {
                    "chart_type": "OLS Residuals-vs-Fitted + Residual Normal Q-Q Diagnostic Panel (PNG+SVG)",
                    "selection_scope": "regression_residual_diagnostics",
                    "figure_path": png_s,
                    "vector_figure_path": svg_s,
                    "relative_png": f"figures/{Path(png_s).name}",
                    "relative_svg": f"figures/{Path(svg_s).name}",
                    "variables": [tcol] + regression_res.get("predictors", []),
                    "why_selected": "Directly audits homoscedasticity (funnel variance shapes) and residual Gaussian departure.",
                    "rejected_alternatives": "Rejected plotting R^2 summary bar without residual variance and curvature inspection.",
                }
            )
        except Exception as fig_exc:
            plt.close("all")
            chart_records.append({"chart_type": "regression_plot_failed", "error": f"{type(fig_exc).__name__}: {fig_exc}"})

    # 3. Bivariate Scatter + Linear OLS Reference + Disjoint Quantile-Bin Median Trend
    valid_assocs = [a for a in associations if a.get("status") == "ok" and a.get("effect_size_value") is not None]
    valid_assocs.sort(key=lambda r: -abs(float(r["effect_size_value"])))
    for assoc in valid_assocs[:max_scatter_plots]:
        try:
            xcol, ycol = assoc["x_col"], assoc["y_col"]
            xu, yu = unit_map.get(xcol), unit_map.get(ycol)
            sub = df[[xcol, ycol]].apply(pd.to_numeric, errors="coerce").dropna()
            sub = sub[np.isfinite(sub[xcol]) & np.isfinite(sub[ycol])]
            if len(sub) < 5:
                continue
            xv = sub[xcol].to_numpy(dtype=float)
            yv = sub[ycol].to_numpy(dtype=float)

            fig, ax = plt.subplots(figsize=(6.4, 4.6), dpi=150)
            ax.scatter(
                xv,
                yv,
                s=16 if len(sub) <= 300 else 10,
                alpha=0.5,
                color="#0284C7",
                edgecolors="none",
                label=f"Observations (n={len(sub)})",
            )
            slope, intercept = np.polyfit(xv, yv, 1)
            xs_line = np.linspace(float(np.min(xv)), float(np.max(xv)), 100)
            ax.plot(xs_line, slope * xs_line + intercept, color="#DC2626", linewidth=1.6, label=f"Linear fit (Pearson r={assoc['pearson']['r']:.3f})")

            if len(sub) >= 30 and sub[xcol].nunique() >= 8:
                qs = np.unique(np.percentile(xv, np.linspace(0, 100, 11)))
                if len(qs) >= 4:
                    bx, by = [], []
                    last_i = len(qs) - 2
                    for idx_q in range(len(qs) - 1):
                        if idx_q < last_i:
                            mask = (xv >= qs[idx_q]) & (xv < qs[idx_q + 1])
                        else:
                            mask = (xv >= qs[idx_q]) & (xv <= qs[idx_q + 1])
                        if np.sum(mask) >= 3:
                            bx.append(float(np.median(xv[mask])))
                            by.append(float(np.median(yv[mask])))
                    if len(bx) >= 3:
                        ax.plot(bx, by, color="#059669", linestyle="--", marker="o", markersize=4, linewidth=1.5, label=f"Disjoint-bin median (Spearman rho={assoc['spearman']['rho']:.3f})")

            ax.set_xlabel(_safe_ascii_if_needed(f"{xcol} ({xu})" if xu else f"{xcol} [unit undocumented]", has_cjk))
            ax.set_ylabel(_safe_ascii_if_needed(f"{ycol} ({yu})" if yu else f"{ycol} [unit undocumented]", has_cjk))
            ax.set_title(_safe_ascii_if_needed(f"{ycol} vs {xcol} ({assoc['test_name']})", has_cjk), fontsize=9.8)
            ax.grid(True, linestyle="--", alpha=0.35)
            ax.legend(fontsize=8)
            fig.tight_layout()
            fpath = figures_dir / f"scatter_{dataset_id}_{ycol}_vs_{xcol}.png".replace("/", "_").replace(" ", "_")
            png_s, svg_s = _save_dual_png_svg(fig, fpath)
            plt.close(fig)

            chart_records.append(
                {
                    "chart_type": "Bivariate Scatter + Linear OLS Reference + Disjoint-Bin Median Trend (PNG+SVG)",
                    "selection_scope": "bivariate_association_diagnostic",
                    "figure_path": png_s,
                    "vector_figure_path": svg_s,
                    "relative_png": f"figures/{Path(png_s).name}",
                    "relative_svg": f"figures/{Path(svg_s).name}",
                    "variables": [xcol, ycol],
                    "why_selected": "Exposes monotonic nonlinearity, zero-inflated clusters, and tail leverage comparing Pearson r vs Spearman rho.",
                    "rejected_alternatives": "Rejected correlation-coefficient-only reporting (Anscombe's quartet hazard).",
                }
            )
        except Exception as fig_exc:
            plt.close("all")
            chart_records.append({"chart_type": "scatter_plot_failed", "error": f"{type(fig_exc).__name__}: {fig_exc}"})

    # 4. Hybrid Pearson (lower) / Spearman (upper) Correlation Matrix Heatmap
    usable_num = [c for c in numeric_cols if c in df.columns][:15]
    if len(usable_num) >= 3:
        try:
            num_df = df[usable_num].apply(pd.to_numeric, errors="coerce")
            p_mat = num_df.corr(method="pearson").to_numpy(dtype=float)
            s_mat = num_df.corr(method="spearman").to_numpy(dtype=float)
            m = len(usable_num)
            hybrid = np.full((m, m), np.nan, dtype=float)
            for i in range(m):
                col_arr = num_df.iloc[:, i].dropna().to_numpy(dtype=float)
                if col_arr.size >= 2 and not _is_effectively_constant(col_arr):
                    hybrid[i, i] = 1.0
                for j in range(m):
                    if i > j:
                        hybrid[i, j] = p_mat[i, j]
                    elif i < j:
                        hybrid[i, j] = s_mat[i, j]

            fig_sz = max(6.2, min(11.0, 0.62 * m + 2.2))
            fig, ax = plt.subplots(figsize=(fig_sz, fig_sz * 0.88), dpi=150)
            im = ax.imshow(hybrid, vmin=-1.0, vmax=1.0, cmap="coolwarm")
            short_labels = [_safe_ascii_if_needed(c[:18], has_cjk) for c in usable_num]
            ax.set_xticks(range(m))
            ax.set_xticklabels(short_labels, rotation=40, ha="right", fontsize=8)
            ax.set_yticks(range(m))
            ax.set_yticklabels(short_labels, fontsize=8)
            if m <= 14:
                for i in range(m):
                    for j in range(m):
                        val = hybrid[i, j]
                        if math.isfinite(val):
                            ax.text(j, i, f"{val:.2f}", ha="center", va="center", fontsize=6.8, color="white" if abs(val) > 0.6 else "#111827")
            fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04, label="Correlation (-1 to +1)")
            ax.set_title("Hybrid Correlation Heatmap (Lower: Pearson r | Upper: Spearman rho)", fontsize=9.8)
            fig.tight_layout()
            fpath = figures_dir / f"corr_heatmap_{dataset_id}.png".replace("/", "_").replace(" ", "_")
            png_s, svg_s = _save_dual_png_svg(fig, fpath)
            plt.close(fig)

            chart_records.append(
                {
                    "chart_type": "Hybrid Correlation Matrix Heatmap (Lower: Pearson r, Upper: Spearman rho, PNG+SVG)",
                    "selection_scope": "multivariate_collinearity_and_rank_correlation_overview",
                    "figure_path": png_s,
                    "vector_figure_path": svg_s,
                    "relative_png": f"figures/{Path(png_s).name}",
                    "relative_svg": f"figures/{Path(svg_s).name}",
                    "variables": usable_num,
                    "why_selected": "Allows instant side-by-side visual detection of collinear predictor clusters and linear-vs-rank discrepancies.",
                    "rejected_alternatives": "Rejected Pearson-only heatmap, which distorts skewed or zero-inflated variables.",
                }
            )
        except Exception as fig_exc:
            plt.close("all")
            chart_records.append({"chart_type": "heatmap_plot_failed", "error": f"{type(fig_exc).__name__}: {fig_exc}"})

    return chart_records
