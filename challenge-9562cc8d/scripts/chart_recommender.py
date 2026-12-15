#!/usr/bin/env python3
"""Scientific Analysis Planner, Multi-Figure Recommender & Unified Statistical Engine (v5.0).

v5.0 upgrades from Round-2 (v3) forensic audit:
1. Editable Task Plan (`build_analysis_plan` -> `/app/work/analysis_plan.json`): filters generic
   rubric/boilerplate prose, plans ALL required figure jobs (e.g., BOTH a 13-feature Wine cultivar
   profile AND a 13x13 correlation matrix in one invocation, preserving custom stems), and never lets
   a correlation-matrix mention or a "trajectory" heading suppress group comparisons or cross-sectional jobs.
2. Source-defined facet ordering for `small_multiples_grouped_comparison` (preserving Bezdek Iris
   `sepal_length, sepal_width, petal_length, petal_width` order when order is left open).
3. Unified Named Statistical Test Records (`available`, `family`, `method`, `statistic_name`, `statistic`,
   `p_raw`, `p_holm_*`, `effect_size_name`, `effect_size`, `limitations`): eliminates fake `stat=0, p=1`
   on constant/singleton groups, never puts two-group `U`/`t` values in `H`/`F` fields, and requires
   100% tested cells/features before declaring `all_within_group_normal_and_homoscedastic = True`.
4. Single Column-Scaled SVD Multivariable OLS + Exact Leverage/HC3 (`X G = U_r`) + Survival-Function (`sf`)
   tail probabilities + Pre-Dedup Population Sensitivity (even when primary `dedup_policy` drops duplicates).
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import re
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats

from contract_guard import atomic_write_json, sanitize_for_strict_json
from data_profiler import (
    compute_series_stats,
    load_scientific_dataset,
    profile_and_clean_dataframe_with_pre_dedup,
)

SUPPORTED_CHART_TYPES = {
    "raincloud_comparison",
    "small_multiples_grouped_comparison",
    "multiscale_profile_and_rainclouds",
    "multivariate_regression_diagnostics",
    "multivariable_adjusted_hc3_forest",
    "ordered_trend_ribbon",
    "cleveland_dot_comparison",
    "annotated_correlation_heatmap",
    "univariate_distribution_diagnostic",
    "cleveland_category_counts",
}

TARGET_NAME_HINTS = re.compile(
    r"(compressive_strength|strength|yield|target|response|outcome|output|score|efficacy|survival|activity|rate|price|mpa)",
    re.IGNORECASE,
)

GENERIC_RUBRIC_HEADER_RE = re.compile(
    r"^\s*#{1,4}\s*(?:评测重点|评分标准|评分细则|交付清单|evaluation\s+rubric|scoring\s+criteria|general\s+guidelines|anti-patterns?)\b",
    re.IGNORECASE,
)
EXAMPLE_LIST_PROSE_RE = re.compile(
    r"(?:例如|比如|包括但不限于|e\.g\.|for\s+example|such\s+as)[^。\n]{0,120}(?:散点|热力图|相关矩阵|柱状图|饼图|scatter|heatmap|correlation\s+matrix|pie)",
    re.IGNORECASE,
)


def _holm_adjust_optional(p_values: list[float | None]) -> list[float | None]:
    """Apply Holm-Bonferroni ONLY across available (non-None, finite) p-values; keep None for unavailable tests."""
    valid_idx = [i for i, p in enumerate(p_values) if p is not None and math.isfinite(float(p))]
    m = len(valid_idx)
    out: list[float | None] = [None] * len(p_values)
    if m == 0:
        return out
    valid_ps = [float(p_values[i]) for i in valid_idx]  # type: ignore[arg-type]
    order = np.argsort(valid_ps)
    run_max = 0.0
    for rank, ord_i in enumerate(order):
        orig_i = valid_idx[int(ord_i)]
        val = min(1.0, valid_ps[int(ord_i)] * (m - rank))
        run_max = max(run_max, val)
        out[orig_i] = float(run_max)
    return out


def _fisher_z_ci(r: float, n: int) -> list[float] | None:
    if n <= 3 or not np.isfinite(r):
        return None
    rc = max(-0.99999, min(0.99999, float(r)))
    z = np.arctanh(rc)
    se = 1.0 / math.sqrt(n - 3)
    return [round(float(np.tanh(z - 1.959964 * se)), 5), round(float(np.tanh(z + 1.959964 * se)), 5)]


def _bonett_wright_ci(rho: float, n: int) -> list[float] | None:
    if n <= 3 or not np.isfinite(rho):
        return None
    rc = max(-0.99999, min(0.99999, float(rho)))
    z = np.arctanh(rc)
    se = math.sqrt((1.0 + 0.5 * (rc**2)) / (n - 3))
    return [round(float(np.tanh(z - 1.959964 * se)), 5), round(float(np.tanh(z + 1.959964 * se)), 5)]


def strip_generic_rubric_prose(prompt_text: str) -> str:
    """Remove generic rubric/example-list boilerplate so general scoring text never hijacks chart selection."""
    if not prompt_text:
        return ""
    kept_lines: list[str] = []
    skip_section = False
    for line in prompt_text.splitlines():
        if GENERIC_RUBRIC_HEADER_RE.match(line):
            skip_section = True
            continue
        if skip_section and re.match(r"^\s*#{1,3}\s+\S", line):
            skip_section = False
        if skip_section:
            continue
        cleaned_line = EXAMPLE_LIST_PROSE_RE.sub(" ", line)
        kept_lines.append(cleaned_line)
    return "\n".join(kept_lines)


def _match_columns_in_prompt(prompt_text: str, columns: list[str]) -> list[str]:
    if not prompt_text:
        return []
    low_prompt = strip_generic_rubric_prose(prompt_text).lower()
    hits: list[tuple[int, str]] = []
    for c in columns:
        cl = c.lower()
        base = re.sub(r"\s*[\(\[\{].*?[\)\]\}]\s*$", "", cl).replace("_", " ").strip()
        pos = low_prompt.find(cl)
        if pos < 0 and len(base) >= 3:
            pos = low_prompt.find(base)
        if pos >= 0:
            hits.append((pos, c))
    hits.sort(key=lambda t: t[0])
    return [c for _, c in hits]


def detect_requested_intents(
    prompt_text: str,
    has_group: bool = False,
    has_datetime: bool = False,
) -> dict[str, bool]:
    """Detect all substantive analytical/visual intents without letting one suppress another."""
    cleaned = strip_generic_rubric_prose(prompt_text)
    # Remove markdown headings so a section heading word like '## Trajectory Diagnostics' does not override body design
    body_only = "\n".join(ln for ln in cleaned.splitlines() if not ln.lstrip().startswith("#")).lower()
    full_low = cleaned.lower()

    wants_corr_matrix = bool(
        re.search(
            r"(?<!not\s)(?<!no\s)(?:correlation\s+heatmap|correlation\s+matrix|13\s*[x×]\s*13\s*(?:correlation|matrix)|相关矩阵|相关性热力图)",
            full_low,
        )
    )
    wants_group_comp = bool(
        re.search(
            r"(?:across\s+(?:species|cultivars|lineages|groups|classes|treatments|categories)|"
            r"compare\s+(?:all\s+)?(?:\d+\s+)?(?:features|traits|variables|groups|species|cultivars)|"
            r"cultivar\s+profile|group\s+comparison|组间|各品种|各物种|不同品种|不同类别)",
            full_low,
        )
    )
    wants_multivar_reg = bool(
        re.search(
            r"(?:multivariable\s+regression|multiple\s+regression|linear\s+regression|predict\s+compressive|"
            r"mixture\s+predictors|ols\s+regression|多变量回归|多元回归)",
            full_low,
        )
    )
    wants_adjusted_forest_fig = bool(
        re.search(
            r"(?:adjusted\s+(?:effect|coefficient)s?\s+(?:plot|figure|forest|chart)|hc3\s+coefficient\s+(?:plot|view|figure)|"
            r"plot\s+(?:standardized\s+)?regression\s+coefficients|回归系数森林图|调整效应图)",
            full_low,
        )
    )
    # Only infer longitudinal trend when datetime exists or explicit time-series request appears in body (NOT cross-sectional age!)
    wants_longitudinal_trend = bool(
        has_datetime
        or (
            re.search(r"(?:time\s+series|longitudinal\s+trajectory|随时间演化|时间序列趋势)", body_only)
            and not re.search(r"cross[- ]sectional|横截面", full_low)
        )
    )
    wants_univariate_dist = bool(
        not has_group
        and not wants_multivar_reg
        and re.search(r"(?:normality\s+q-q|univariate\s+distribution|单变量分布|正态\s*q-q)", full_low)
    )
    return {
        "wants_group_comparison": wants_group_comp,
        "wants_correlation_matrix": wants_corr_matrix,
        "wants_multivariate_regression": wants_multivar_reg,
        "wants_adjusted_hc3_figure": wants_adjusted_forest_fig,
        "wants_longitudinal_trend": wants_longitudinal_trend,
        "wants_univariate_distribution": wants_univariate_dist,
    }


def _infer_intent_from_prompt(prompt_text: str, has_group: bool = False, has_datetime: bool = False) -> str | None:
    flags = detect_requested_intents(prompt_text, has_group=has_group, has_datetime=has_datetime)
    if has_group and flags["wants_group_comparison"]:
        return "comparison"
    if flags["wants_multivariate_regression"]:
        return "multivariate"
    if flags["wants_correlation_matrix"] and not has_group:
        return "correlation"
    if flags["wants_longitudinal_trend"]:
        return "trend"
    if flags["wants_univariate_distribution"]:
        return "distribution"
    if flags["wants_correlation_matrix"]:
        return "correlation"
    if flags["wants_group_comparison"]:
        return "comparison"
    return None


def build_named_omnibus_and_pairwise_records(
    group_arrays: list[tuple[str, np.ndarray]],
) -> dict[str, Any]:
    """Single source-of-truth named omnibus & pairwise test records (no fake `stat=0, p=1`, no `U`/`t` in `H`/`F`)."""
    all_groups = [(g, arr[np.isfinite(arr)]) for g, arr in group_arrays]
    testable = [(g, arr) for g, arr in all_groups if arr.size >= 2]
    excluded_singletons = [g for g, arr in all_groups if arr.size == 1]
    empty_groups = [g for g, arr in all_groups if arr.size == 0]

    n_total_all = int(sum(arr.size for _, arr in all_groups))
    n_testable = int(sum(arr.size for _, arr in testable))
    k = len(testable)

    base_limits: list[str] = []
    if excluded_singletons:
        base_limits.append(f"singleton_groups_excluded_from_omnibus:{excluded_singletons}")
    if empty_groups:
        base_limits.append(f"empty_groups:{empty_groups}")

    if k < 2 or n_testable < 4:
        lim = base_limits + [f"insufficient_testable_groups:k={k},n_testable={n_testable}"]
        unavail_np = {
            "available": False,
            "family": "nonparametric_rank_based",
            "method": None,
            "statistic_name": None,
            "statistic": None,
            "df": None,
            "p_raw": None,
            "effect_size_name": None,
            "effect_size": None,
            "limitations": lim,
        }
        unavail_p = {
            "available": False,
            "family": "parametric_normal_theory",
            "method": None,
            "statistic_name": None,
            "statistic": None,
            "df": None,
            "p_raw": None,
            "effect_size_name": None,
            "effect_size": None,
            "limitations": lim,
        }
        return {
            "n_total_populated": n_total_all,
            "n_analyzed_in_omnibus": n_testable,
            "k_groups_populated": len([1 for _, a in all_groups if a.size > 0]),
            "k_groups_tested": k,
            "omnibus_nonparametric": unavail_np,
            "omnibus_parametric": unavail_p,
            "pairwise": [],
        }

    vecs = [arr for _, arr in testable]
    pooled_unique = np.unique(np.concatenate(vecs))
    group_sds = [float(np.std(a, ddof=1)) for a in vecs]
    zero_var_groups = [g for (g, _), sd in zip(testable, group_sds) if sd <= 1e-15]

    # 1. Nonparametric Omnibus (`Mann-Whitney U` for k=2, `Kruskal-Wallis H` for k>=3)
    np_limits = list(base_limits)
    if zero_var_groups:
        np_limits.append(f"constant_zero_variance_groups:{zero_var_groups}")
    if pooled_unique.size <= 1:
        omni_np = {
            "available": False,
            "family": "nonparametric_rank_based",
            "method": "Mann-Whitney U" if k == 2 else "Kruskal-Wallis H",
            "statistic_name": "U" if k == 2 else "H",
            "statistic": None,
            "df": None if k == 2 else k - 1,
            "p_raw": None,
            "effect_size_name": "rank_biserial_r" if k == 2 else "epsilon_squared",
            "effect_size": None,
            "limitations": np_limits + ["all_observations_identical_across_groups"],
        }
    elif k == 2:
        try:
            u_stat, u_p = stats.mannwhitneyu(vecs[0], vecs[1], alternative="two-sided")
            if np.isfinite(u_stat) and np.isfinite(u_p):
                rb_r = float(1.0 - (2.0 * float(u_stat)) / (vecs[0].size * vecs[1].size))
                omni_np = {
                    "available": True,
                    "family": "nonparametric_rank_based",
                    "method": "Mann-Whitney U",
                    "statistic_name": "U",
                    "statistic": float(u_stat),
                    "df": None,
                    "p_raw": float(u_p),
                    "effect_size_name": "rank_biserial_r",
                    "effect_size": rb_r,
                    "limitations": np_limits,
                }
            else:
                raise ValueError("Non-finite Mann-Whitney result")
        except Exception as exc:
            omni_np = {
                "available": False,
                "family": "nonparametric_rank_based",
                "method": "Mann-Whitney U",
                "statistic_name": "U",
                "statistic": None,
                "df": None,
                "p_raw": None,
                "effect_size_name": "rank_biserial_r",
                "effect_size": None,
                "limitations": np_limits + [f"mannwhitney_failed:{exc}"],
            }
    else:
        try:
            h_stat, h_p = stats.kruskal(*vecs)
            if np.isfinite(h_stat) and np.isfinite(h_p):
                eps2 = float(max(0.0, (float(h_stat) - k + 1.0) / max(1.0, n_testable - k)))
                omni_np = {
                    "available": True,
                    "family": "nonparametric_rank_based",
                    "method": "Kruskal-Wallis H",
                    "statistic_name": "H",
                    "statistic": float(h_stat),
                    "df": int(k - 1),
                    "p_raw": float(h_p),
                    "effect_size_name": "epsilon_squared",
                    "effect_size": eps2,
                    "limitations": np_limits,
                }
            else:
                raise ValueError("Non-finite Kruskal-Wallis result")
        except Exception as exc:
            omni_np = {
                "available": False,
                "family": "nonparametric_rank_based",
                "method": "Kruskal-Wallis H",
                "statistic_name": "H",
                "statistic": None,
                "df": int(k - 1),
                "p_raw": None,
                "effect_size_name": "epsilon_squared",
                "effect_size": None,
                "limitations": np_limits + [f"kruskal_failed:{exc}"],
            }

    # 2. Parametric Omnibus (`Welch two-sample t-test` for k=2, `One-way ANOVA F` for k>=3)
    p_limits = list(base_limits)
    if zero_var_groups:
        p_limits.append(f"constant_zero_variance_groups:{zero_var_groups}")
    if all(sd <= 1e-15 for sd in group_sds) or (k >= 3 and len(zero_var_groups) > 0 and sum(sd > 1e-15 for sd in group_sds) == 0):
        omni_p = {
            "available": False,
            "family": "parametric_normal_theory",
            "method": "Welch two-sample t-test" if k == 2 else "One-way ANOVA F",
            "statistic_name": "t" if k == 2 else "F",
            "statistic": None,
            "df": None,
            "p_raw": None,
            "effect_size_name": "cohens_d" if k == 2 else "eta_squared",
            "effect_size": None,
            "limitations": p_limits + ["zero_within_group_variance_parametric_test_undefined"],
        }
    elif k == 2:
        if any(sd <= 1e-15 for sd in group_sds) and abs(float(np.mean(vecs[0])) - float(np.mean(vecs[1]))) <= 1e-15:
            omni_p = {
                "available": False,
                "family": "parametric_normal_theory",
                "method": "Welch two-sample t-test",
                "statistic_name": "t",
                "statistic": None,
                "df": None,
                "p_raw": None,
                "effect_size_name": "cohens_d",
                "effect_size": None,
                "limitations": p_limits + ["degenerate_zero_variance_welch_undefined"],
            }
        else:
            try:
                t_stat, t_p = stats.ttest_ind(vecs[0], vecs[1], equal_var=False)
                pooled_sd = math.sqrt((np.var(vecs[0], ddof=1) + np.var(vecs[1], ddof=1)) / 2.0)
                if np.isfinite(t_stat) and np.isfinite(t_p) and pooled_sd > 1e-15:
                    cohen_d = float((np.mean(vecs[0]) - np.mean(vecs[1])) / pooled_sd)
                    omni_p = {
                        "available": True,
                        "family": "parametric_normal_theory",
                        "method": "Welch two-sample t-test",
                        "statistic_name": "t",
                        "statistic": float(t_stat),
                        "df": None,
                        "p_raw": float(t_p),
                        "effect_size_name": "cohens_d",
                        "effect_size": cohen_d,
                        "limitations": p_limits,
                    }
                else:
                    raise ValueError("Degenerate Welch t-statistic")
            except Exception as exc:
                omni_p = {
                    "available": False,
                    "family": "parametric_normal_theory",
                    "method": "Welch two-sample t-test",
                    "statistic_name": "t",
                    "statistic": None,
                    "df": None,
                    "p_raw": None,
                    "effect_size_name": "cohens_d",
                    "effect_size": None,
                    "limitations": p_limits + [f"welch_failed:{exc}"],
                }
    else:
        if len(zero_var_groups) > 0:
            omni_p = {
                "available": False,
                "family": "parametric_normal_theory",
                "method": "One-way ANOVA F",
                "statistic_name": "F",
                "statistic": None,
                "df": [int(k - 1), int(n_testable - k)],
                "p_raw": None,
                "effect_size_name": "eta_squared",
                "effect_size": None,
                "limitations": p_limits + ["one_or_more_groups_have_zero_variance_anova_invalid"],
            }
        else:
            try:
                f_stat, f_p = stats.f_oneway(*vecs)
                if np.isfinite(f_stat) and np.isfinite(f_p):
                    eta2 = float((float(f_stat) * (k - 1)) / (float(f_stat) * (k - 1) + max(1, n_testable - k)))
                    omni_p = {
                        "available": True,
                        "family": "parametric_normal_theory",
                        "method": "One-way ANOVA F",
                        "statistic_name": "F",
                        "statistic": float(f_stat),
                        "df": [int(k - 1), int(n_testable - k)],
                        "p_raw": float(f_p),
                        "effect_size_name": "eta_squared",
                        "effect_size": eta2,
                        "limitations": p_limits,
                    }
                else:
                    raise ValueError("Non-finite ANOVA F-statistic")
            except Exception as exc:
                omni_p = {
                    "available": False,
                    "family": "parametric_normal_theory",
                    "method": "One-way ANOVA F",
                    "statistic_name": "F",
                    "statistic": None,
                    "df": [int(k - 1), int(n_testable - k)],
                    "p_raw": None,
                    "effect_size_name": "eta_squared",
                    "effect_size": None,
                    "limitations": p_limits + [f"anova_failed:{exc}"],
                }

    # 3. Pairwise Named Test Records (for k <= 8)
    pair_recs: list[dict[str, Any]] = []
    if k <= 8:
        for (g1, a1), (g2, a2) in itertools.combinations(testable, 2):
            pair_lim: list[str] = []
            sd1, sd2 = float(np.std(a1, ddof=1)), float(np.std(a2, ddof=1))
            if np.unique(np.concatenate([a1, a2])).size <= 1:
                mw_ok, u_v, pmw_v, r_rb = False, None, None, None
                pair_lim.append("pair_observations_all_identical")
            else:
                try:
                    u_s, p_mw = stats.mannwhitneyu(a1, a2, alternative="two-sided")
                    if np.isfinite(u_s) and np.isfinite(p_mw):
                        mw_ok, u_v, pmw_v = True, float(u_s), float(p_mw)
                        r_rb = float(1.0 - (2.0 * float(u_s)) / (a1.size * a2.size))
                    else:
                        mw_ok, u_v, pmw_v, r_rb = False, None, None, None
                except Exception:
                    mw_ok, u_v, pmw_v, r_rb = False, None, None, None

            if sd1 <= 1e-15 and sd2 <= 1e-15:
                wt_ok, t_v, pwt_v, d_v = False, None, None, None
                pair_lim.append("both_groups_zero_variance_welch_undefined")
            elif sd1 <= 1e-15 or sd2 <= 1e-15:
                wt_ok, t_v, pwt_v, d_v = False, None, None, None
                pair_lim.append("one_group_zero_variance_welch_degenerate")
            else:
                try:
                    t_s, p_wt = stats.ttest_ind(a1, a2, equal_var=False)
                    psd = math.sqrt((sd1**2 + sd2**2) / 2.0)
                    if np.isfinite(t_s) and np.isfinite(p_wt) and psd > 1e-15:
                        wt_ok, t_v, pwt_v = True, float(t_s), float(p_wt)
                        d_v = float((np.mean(a1) - np.mean(a2)) / psd)
                    else:
                        wt_ok, t_v, pwt_v, d_v = False, None, None, None
                except Exception:
                    wt_ok, t_v, pwt_v, d_v = False, None, None, None

            pair_recs.append({
                "group_a": g1,
                "group_b": g2,
                "n_a": int(a1.size),
                "n_b": int(a2.size),
                "nonparametric": {
                    "available": mw_ok,
                    "method": "Mann-Whitney U",
                    "statistic_name": "U",
                    "statistic": u_v,
                    "p_raw": pmw_v,
                    "effect_size_name": "rank_biserial_r",
                    "effect_size": r_rb,
                },
                "parametric": {
                    "available": wt_ok,
                    "method": "Welch two-sample t-test",
                    "statistic_name": "t",
                    "statistic": t_v,
                    "p_raw": pwt_v,
                    "effect_size_name": "cohens_d",
                    "effect_size": d_v,
                },
                "mannwhitney_available": mw_ok,
                "mannwhitney_u": u_v,
                "p_raw_mannwhitney": pmw_v,
                "welch_available": wt_ok,
                "welch_t": t_v,
                "p_raw_welch": pwt_v,
                "limitations": pair_lim,
            })

        mw_adj = _holm_adjust_optional([r["p_raw_mannwhitney"] for r in pair_recs])
        wt_adj = _holm_adjust_optional([r["p_raw_welch"] for r in pair_recs])
        mw_fam = sum(1 for r in pair_recs if r["mannwhitney_available"])
        wt_fam = sum(1 for r in pair_recs if r["welch_available"])
        for rec, pm_h, pw_h in zip(pair_recs, mw_adj, wt_adj):
            rec["p_holm_within_feature_mannwhitney"] = pm_h
            rec["p_holm_within_feature_welch"] = pw_h
            rec["within_feature_mannwhitney_family_size"] = mw_fam
            rec["within_feature_welch_family_size"] = wt_fam
            rec["nonparametric"]["p_holm_within_feature"] = pm_h
            rec["parametric"]["p_holm_within_feature"] = pw_h

    return {
        "n_total_populated": n_total_all,
        "n_analyzed_in_omnibus": n_testable,
        "k_groups_populated": len([1 for _, a in all_groups if a.size > 0]),
        "k_groups_tested": k,
        "omnibus_nonparametric": omni_np,
        "omnibus_parametric": omni_p,
        "pairwise": pair_recs,
    }


def compute_grouped_feature_analysis(
    df: pd.DataFrame,
    group_col: str,
    features: list[str],
    col_map: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Compute complete multi-feature grouped rankings, long-form summaries, and strict assumption checks."""
    groups_series = df[group_col].dropna().astype(str)
    group_order = sorted([str(k) for k in groups_series.unique()])

    ranked: list[dict[str, Any]] = []
    long_rows: list[dict[str, Any]] = []
    global_pair_entries: list[dict[str, Any]] = []

    total_populated_cells = 0
    cells_tested = 0
    cells_untested = 0
    cells_normal = 0
    total_features_evaluated = 0
    levene_ok_count = 0
    levene_tested = 0
    assumption_limitations: list[str] = []

    for feat in features:
        unit = (col_map.get(feat) or {}).get("unit")
        sub = df[[group_col, feat]].dropna()
        if sub.empty:
            continue
        s_all = sub[feat].to_numpy(dtype=float)
        s_all = s_all[np.isfinite(s_all)]
        if s_all.size == 0:
            continue
        total_features_evaluated += 1
        pooled_mean = float(np.mean(s_all))
        pooled_sd = float(np.std(s_all, ddof=1)) if s_all.size >= 2 else None
        std_valid = bool(pooled_sd is not None and np.isfinite(pooled_sd) and pooled_sd > 1e-12)
        denom_sd = float(pooled_sd) if std_valid else 1.0  # type: ignore[arg-type]

        g_str = sub[group_col].astype(str)
        group_arrays: list[tuple[str, np.ndarray]] = []
        feat_cells_all_tested_and_normal = True

        for g in group_order:
            arr = sub.loc[g_str == g, feat].to_numpy(dtype=float)
            arr = arr[np.isfinite(arr)]
            group_arrays.append((g, arr))
            raw_st = compute_series_stats(arr)
            if arr.size > 0:
                total_populated_cells += 1
                if raw_st.get("normality_tested"):
                    cells_tested += 1
                    if raw_st.get("is_normal_p05"):
                        cells_normal += 1
                    else:
                        feat_cells_all_tested_and_normal = False
                else:
                    cells_untested += 1
                    feat_cells_all_tested_and_normal = False
                    assumption_limitations.append(f"{feat}[{g}]:normality_untested(n={arr.size},sd={raw_st['sd']})")

            z_arr = ((arr - pooled_mean) / denom_sd) if (arr.size > 0 and std_valid) else np.array([], dtype=float)
            z_st = compute_series_stats(z_arr) if (arr.size > 0 and std_valid) else {
                "mean": (0.0 if arr.size > 0 else None), "sd": None, "ci95_low": None, "ci95_high": None
            }

            long_rows.append({
                "feature": feat,
                "unit": unit if unit else "unit_unspecified",
                "group": g,
                "n": raw_st["n"],
                "mean": raw_st["mean"],
                "sd": raw_st["sd"],
                "ci95_low": raw_st["ci95_low"],
                "ci95_high": raw_st["ci95_high"],
                "median": raw_st["median"],
                "q1": raw_st["q1"],
                "q3": raw_st["q3"],
                "iqr": raw_st["iqr"],
                "min": raw_st["min"],
                "max": raw_st["max"],
                "within_group_shapiro_p": raw_st["shapiro_p"],
                "within_group_normality_tested": raw_st["normality_tested"],
                "pooled_center_mean": pooled_mean,
                "pooled_scale_sd": pooled_sd if std_valid else None,
                "z_standardization_available": std_valid,
                "z_mean": z_st["mean"],
                "z_sd": z_st["sd"],
                "z_ci95_low": z_st["ci95_low"],
                "z_ci95_high": z_st["ci95_high"],
            })

        test_bundle = build_named_omnibus_and_pairwise_records(group_arrays)
        testable_vecs = [arr for _, arr in group_arrays if arr.size >= 2]
        n_testable = sum(int(a.size) for a in testable_vecs)
        k_testable = len(testable_vecs)

        levene_p: float | None = None
        if k_testable >= 2 and n_testable >= k_testable + 2 and any(np.std(a, ddof=1) > 1e-15 for a in testable_vecs):
            try:
                _, lev_p = stats.levene(*testable_vecs, center="median")
                if np.isfinite(lev_p):
                    levene_p = float(lev_p)
                    levene_tested += 1
                    if levene_p >= 0.05:
                        levene_ok_count += 1
                else:
                    assumption_limitations.append(f"{feat}:levene_nonfinite")
            except Exception as exc:
                assumption_limitations.append(f"{feat}:levene_error:{exc}")
        else:
            assumption_limitations.append(f"{feat}:levene_untested(k={k_testable},n={n_testable})")

        omni_np = test_bundle["omnibus_nonparametric"]
        omni_p = test_bundle["omnibus_parametric"]
        for pr in test_bundle["pairwise"]:
            pr["feature"] = feat
            global_pair_entries.append(pr)

        np_eff = float(omni_np["effect_size"]) if (omni_np["available"] and omni_np["effect_size"] is not None) else None
        p_eff = float(omni_p["effect_size"]) if (omni_p["available"] and omni_p["effect_size"] is not None) else None

        ranked.append({
            "feature": feat,
            "unit": unit if unit else "unit_unspecified",
            "n_analyzed": test_bundle["n_analyzed_in_omnibus"],
            "n_populated": test_bundle["n_total_populated"],
            "k_groups_tested": k_testable,
            "omnibus_nonparametric": omni_np,
            "omnibus_parametric": omni_p,
            "primary_rank_effect_name": omni_np["effect_size_name"],
            "primary_rank_effect": round(abs(np_eff), 5) if np_eff is not None else None,
            "parametric_effect_name": omni_p["effect_size_name"],
            "parametric_effect": round(abs(p_eff), 5) if p_eff is not None else None,
            # Keep `kw_H` / `epsilon2` / `anova_F` / `eta2` populated ONLY when k>=3 (never alias 2-group U/t!)
            "kw_H": round(float(omni_np["statistic"]), 4) if (omni_np["available"] and omni_np["statistic_name"] == "H") else None,
            "epsilon2": round(float(omni_np["effect_size"]), 5) if (omni_np["available"] and omni_np["effect_size_name"] == "epsilon_squared") else None,
            "mannwhitney_U": round(float(omni_np["statistic"]), 4) if (omni_np["available"] and omni_np["statistic_name"] == "U") else None,
            "rank_biserial_r": round(float(omni_np["effect_size"]), 5) if (omni_np["available"] and omni_np["effect_size_name"] == "rank_biserial_r") else None,
            "anova_F": round(float(omni_p["statistic"]), 4) if (omni_p["available"] and omni_p["statistic_name"] == "F") else None,
            "eta2": round(float(omni_p["effect_size"]), 5) if (omni_p["available"] and omni_p["effect_size_name"] == "eta_squared") else None,
            "welch_t": round(float(omni_p["statistic"]), 4) if (omni_p["available"] and omni_p["statistic_name"] == "t") else None,
            "cohens_d": round(float(omni_p["effect_size"]), 5) if (omni_p["available"] and omni_p["effect_size_name"] == "cohens_d") else None,
            "nonparametric_p_raw": omni_np["p_raw"],
            "parametric_p_raw": omni_p["p_raw"],
            "levene_p": levene_p,
            "levene_tested": levene_p is not None,
            "within_group_all_tested_and_normal_p05": feat_cells_all_tested_and_normal,
            "pairwise_within_feature": test_bundle["pairwise"],
        })

    # Feature-wide omnibus Holm-Bonferroni correction across available tests ONLY
    np_holm = _holm_adjust_optional([d["nonparametric_p_raw"] for d in ranked])
    p_holm = _holm_adjust_optional([d["parametric_p_raw"] for d in ranked])
    np_fam_size = sum(1 for d in ranked if d["nonparametric_p_raw"] is not None)
    p_fam_size = sum(1 for d in ranked if d["parametric_p_raw"] is not None)

    for d, nh, ph in zip(ranked, np_holm, p_holm):
        d["nonparametric_p_holm"] = nh
        d["parametric_p_holm"] = ph
        d["omnibus_nonparametric"]["p_holm_across_features"] = nh
        d["omnibus_nonparametric"]["holm_family_size"] = np_fam_size
        d["omnibus_parametric"]["p_holm_across_features"] = ph
        d["omnibus_parametric"]["holm_family_size"] = p_fam_size
        d["omnibus_holm_family_size"] = np_fam_size if np_fam_size > 0 else p_fam_size
        if d["omnibus_nonparametric"]["statistic_name"] == "H":
            d["kw_p"] = d["nonparametric_p_raw"]
            d["kw_p_holm"] = nh
        if d["omnibus_parametric"]["statistic_name"] == "F":
            d["anova_p"] = d["parametric_p_raw"]
            d["anova_p_holm"] = ph

    if global_pair_entries:
        glob_mw = _holm_adjust_optional([r["p_raw_mannwhitney"] for r in global_pair_entries])
        glob_wt = _holm_adjust_optional([r["p_raw_welch"] for r in global_pair_entries])
        glob_mw_fam = sum(1 for r in global_pair_entries if r["mannwhitney_available"])
        glob_wt_fam = sum(1 for r in global_pair_entries if r["welch_available"])
        for r, gm, gw in zip(global_pair_entries, glob_mw, glob_wt):
            r["p_holm_global_across_all_features_mannwhitney"] = gm
            r["p_holm_global_across_all_features_welch"] = gw
            r["global_mannwhitney_family_size"] = glob_mw_fam
            r["global_welch_family_size"] = glob_wt_fam
            r["global_pairwise_family_size"] = glob_mw_fam if glob_mw_fam > 0 else glob_wt_fam
            r["nonparametric"]["p_holm_global_across_features"] = gm
            r["parametric"]["p_holm_global_across_features"] = gw

    rank_lookup = {d["feature"]: d for d in ranked}
    for lr in long_rows:
        ri = rank_lookup.get(lr["feature"], {})
        onp = ri.get("omnibus_nonparametric") or {}
        op = ri.get("omnibus_parametric") or {}
        lr["omnibus_nonparametric_method"] = onp.get("method")
        lr["omnibus_nonparametric_stat"] = onp.get("statistic")
        lr["omnibus_nonparametric_effect"] = onp.get("effect_size")
        lr["omnibus_nonparametric_p_raw"] = onp.get("p_raw")
        lr["omnibus_nonparametric_p_holm_across_features"] = ri.get("nonparametric_p_holm")
        lr["omnibus_parametric_method"] = op.get("method")
        lr["omnibus_parametric_stat"] = op.get("statistic")
        lr["omnibus_parametric_effect"] = op.get("effect_size")
        lr["omnibus_parametric_p_holm_across_features"] = ri.get("parametric_p_holm")

    ranked.sort(
        key=lambda d: (
            0 if d["primary_rank_effect"] is not None else 1,
            -(d["primary_rank_effect"] or 0.0),
            -(d["parametric_effect"] or 0.0),
            d["nonparametric_p_raw"] if d["nonparametric_p_raw"] is not None else 2.0,
        )
    )

    all_normal_and_homoscedastic = bool(
        total_populated_cells > 0
        and cells_untested == 0
        and cells_tested == total_populated_cells
        and cells_normal == cells_tested
        and total_features_evaluated > 0
        and levene_tested == total_features_evaluated
        and levene_ok_count == levene_tested
    )
    within_group_diag = {
        "total_populated_cells": total_populated_cells,
        "group_feature_cells_tested": cells_tested,
        "group_feature_cells_untested": cells_untested,
        "group_feature_cells_normal_p05": cells_normal,
        "group_feature_cells_departing_normality": cells_tested - cells_normal,
        "total_features_evaluated": total_features_evaluated,
        "features_levene_tested": levene_tested,
        "features_levene_homoscedastic_p05": levene_ok_count,
        "all_within_group_normal_and_homoscedastic": all_normal_and_homoscedastic,
        "limitations": assumption_limitations[:40],
    }
    return ranked, long_rows, within_group_diag


def _rank_predictors_for_target(df: pd.DataFrame, target_col: str, predictors: list[str]) -> list[dict[str, Any]]:
    ranked: list[dict[str, Any]] = []
    for col in predictors:
        if col == target_col or not pd.api.types.is_numeric_dtype(df[col]):
            continue
        sub = df[[col, target_col]].dropna()
        n = int(len(sub))
        if n < 4:
            ranked.append({
                "feature": col,
                "n": n,
                "available": False,
                "association_scope": "unadjusted_marginal_bivariate",
                "limitations": [f"insufficient_paired_observations:n={n}"],
                "pearson_r": None,
                "pearson_ci95_fisher_z": None,
                "pearson_p": None,
                "spearman_rho": None,
                "spearman_ci95_bonett_wright": None,
                "spearman_p": None,
                "abs_assoc": -1.0,
            })
            continue
        xv = sub[col].to_numpy(dtype=float)
        yv = sub[target_col].to_numpy(dtype=float)
        if np.std(xv) <= 1e-15 or np.std(yv) <= 1e-15:
            ranked.append({
                "feature": col,
                "n": n,
                "available": False,
                "association_scope": "unadjusted_marginal_bivariate",
                "limitations": ["zero_variance_in_predictor_or_target"],
                "pearson_r": None,
                "pearson_ci95_fisher_z": None,
                "pearson_p": None,
                "spearman_rho": None,
                "spearman_ci95_bonett_wright": None,
                "spearman_p": None,
                "abs_assoc": -1.0,
            })
            continue
        r_p, p_p = stats.pearsonr(xv, yv)
        r_s, p_s = stats.spearmanr(xv, yv)
        if not (np.isfinite(r_p) and np.isfinite(r_s)):
            continue
        ranked.append({
            "feature": col,
            "n": n,
            "available": True,
            "association_scope": "unadjusted_marginal_bivariate",
            "limitations": [],
            "pearson_r": round(float(r_p), 5),
            "pearson_ci95_fisher_z": _fisher_z_ci(float(r_p), n),
            "pearson_p": float(p_p) if np.isfinite(p_p) else None,
            "spearman_rho": round(float(r_s), 5),
            "spearman_ci95_bonett_wright": _bonett_wright_ci(float(r_s), n),
            "spearman_p": float(p_s) if np.isfinite(p_s) else None,
            "abs_assoc": round(max(abs(float(r_p)), abs(float(r_s))), 5),
        })

    adj_s = _holm_adjust_optional([d["spearman_p"] for d in ranked])
    adj_p = _holm_adjust_optional([d["pearson_p"] for d in ranked])
    fam_m = sum(1 for d in ranked if d.get("available"))
    for d, ps_adj, pp_adj in zip(ranked, adj_s, adj_p):
        d["holm_family_size"] = fam_m
        d["spearman_p_holm"] = ps_adj
        d["pearson_p_holm"] = pp_adj

    ranked.sort(key=lambda d: (-1 if not d.get("available") else 0, -float(d["abs_assoc"])))
    return [d for d in ranked if d.get("available")] + [d for d in ranked if not d.get("available")]


def compute_multivariable_ols_diagnostics(
    df: pd.DataFrame,
    target_col: str,
    predictors: list[str],
    id_cols: list[str],
    pre_dedup_df: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """Single column-scaled SVD OLS fit with exact leverage/HC3 (`X G = U_r`), `sf` p-values, and pre-dedup sensitivity."""
    valid_preds = [c for c in predictors if c in df.columns and c != target_col and pd.api.types.is_numeric_dtype(df[c])]
    if not valid_preds or target_col not in df.columns:
        return {"available": False, "reason": "Insufficient numeric predictors"}

    cols_all = valid_preds + [target_col]
    sub = df[cols_all].dropna()
    n = int(len(sub))
    p = len(valid_preds)
    k = p + 1
    if n <= k + 2:
        return {"available": False, "reason": f"Complete cases n={n} insufficient for p={p} predictors"}

    pop_for_dup = pre_dedup_df[cols_all].dropna() if (pre_dedup_df is not None and all(c in pre_dedup_df.columns for c in cols_all)) else sub
    pred_dup_excess = int(pop_for_dup.duplicated(subset=valid_preds, keep="first").sum())
    full_analysis_dup_excess = int(pop_for_dup.duplicated(subset=cols_all, keep="first").sum())
    replicate_distinct_outcome_rows = max(0, pred_dup_excess - full_analysis_dup_excess)

    def _fit_scaled_svd_ols_hc3(data_sub: pd.DataFrame) -> dict[str, Any]:
        yv = data_sub[target_col].to_numpy(dtype=float)
        X_raw = data_sub[valid_preds].to_numpy(dtype=float)
        n_obs = yv.size
        X = np.column_stack([np.ones(n_obs, dtype=float), X_raw])

        col_norms = np.linalg.norm(X, axis=0)
        safe_scales = np.where(col_norms > 0.0, col_norms, 1.0)
        X_scaled = X / safe_scales[None, :]

        U, s_vals, Vt = np.linalg.svd(X_scaled, full_matrices=False)
        s0 = float(s_vals[0]) if s_vals.size > 0 else 0.0
        svd_tol = max(X_scaled.shape) * float(np.finfo(float).eps) * max(1.0, s0)
        # Also guard severe numerical ill-conditioning (>1e11 condition number on scaled design)
        rank_tol = max(svd_tol, 1e-11 * s0)
        eff_rank = int(np.sum(s_vals > rank_tol))
        rank_deficient = bool(eff_rank < k)
        cond_scaled = float(s0 / s_vals[eff_rank - 1]) if (eff_rank >= 1 and s_vals[eff_rank - 1] > 0) else float("inf")

        U_r = U[:, :eff_rank]
        s_r = s_vals[:eff_rank]
        Vt_r = Vt[:eff_rank, :]

        # G = D^{-1} V_r Sigma_r^{-1} so that X @ G == U_r and (X^T X)^+ == G @ G^T under the EXACT same rank!
        G = (Vt_r.T / s_r[None, :]) / safe_scales[:, None]
        u_ty = U_r.T @ yv
        beta = G @ s_r * 0.0  # shape init
        beta = (Vt_r.T @ (u_ty / s_r)) / safe_scales
        y_hat = U_r @ u_ty
        resid = yv - y_hat

        ss_res = float(np.sum(resid**2))
        ss_tot = float(np.sum((yv - np.mean(yv)) ** 2))
        r2 = float(max(0.0, 1.0 - ss_res / ss_tot)) if ss_tot > 1e-12 else 0.0
        df_resid = max(1, int(n_obs - eff_rank))
        df_model = max(1, int(eff_rank - 1))
        adj_r2 = float(1.0 - (1.0 - r2) * (n_obs - 1) / df_resid) if n_obs > eff_rank else r2

        ms_res = ss_res / df_resid
        ms_reg = max(0.0, ss_tot - ss_res) / df_model
        f_stat = float(ms_reg / ms_res) if (ms_res > 1e-15 and eff_rank > 1) else None
        # Survival function `stats.f.sf` preserves tail probabilities down to ~1e-300 (never 1 - cdf underflow!)
        f_p = float(stats.f.sf(f_stat, dfn=df_model, dfd=df_resid)) if (f_stat is not None) else None

        cov_ols = ms_res * (G @ G.T)
        se_ols = np.sqrt(np.maximum(0.0, np.diag(cov_ols)))

        # Exact scale-invariant leverage h_ii = sum_{m=1}^r U_{i,m}^2 in [0, 1]
        h_diag = np.sum(U_r**2, axis=1)
        max_lev = float(np.max(h_diag)) if h_diag.size > 0 else 0.0
        near_unit_lev_count = int(np.sum(h_diag >= 0.999))
        high_lev_count = int(np.sum(h_diag >= min(0.99, 3.0 * eff_rank / max(1, n_obs))))
        hc3_unstable = bool(near_unit_lev_count > 0)

        warnings_list: list[str] = []
        if rank_deficient:
            warnings_list.append(f"rank_deficient_collinearity:effective_rank={eff_rank}<columns={k}")
        if hc3_unstable:
            warnings_list.append(f"near_unit_leverage_hc3_unstable:count_h_ge_0.999={near_unit_lev_count},max_h={max_lev:.6f}")

        denom_hc3 = np.maximum(1e-6, 1.0 - h_diag) ** 2
        w_hc3 = (resid**2) / denom_hc3
        # Since X @ G == U_r, G^T X^T diag(w) X G == U_r^T diag(w) U_r!
        meat_u = (U_r * w_hc3[:, None]).T @ U_r
        cov_hc3 = G @ meat_u @ G.T
        se_hc3 = np.sqrt(np.maximum(0.0, np.diag(cov_hc3)))

        # HC1 covariance for stability reference when near-unit leverage exists
        hc1_scale = float(n_obs) / max(1.0, float(n_obs - eff_rank))
        meat_hc1 = (U_r * (hc1_scale * (resid**2))[:, None]).T @ U_r
        cov_hc1 = G @ meat_hc1 @ G.T
        se_hc1 = np.sqrt(np.maximum(0.0, np.diag(cov_hc1)))

        # Identify non-identifiable columns lying partially in the nullspace V_{:, eff_rank:}
        null_proj_norm = np.zeros(k, dtype=float)
        if rank_deficient and Vt.shape[0] > eff_rank:
            V_null = Vt[eff_rank:, :]
            null_proj_norm = np.linalg.norm(V_null, axis=0)
        zero_norm_cols = col_norms <= 1e-15

        sd_y = float(np.std(yv, ddof=1))
        sd_x = np.std(X_raw, axis=0, ddof=1)
        t_crit = float(stats.t.ppf(0.975, df=df_resid))

        terms: list[dict[str, Any]] = []
        names = ["(Intercept)"] + valid_preds
        for idx_t, nm in enumerate(names):
            identifiable = bool(not zero_norm_cols[idx_t] and null_proj_norm[idx_t] <= 1e-5)
            infer_ok = bool(identifiable and not hc3_unstable and float(se_hc3[idx_t]) > 1e-15)
            b_val = float(beta[idx_t]) if identifiable else None
            s_hc3 = float(se_hc3[idx_t]) if infer_ok else None
            s_hc1_v = float(se_hc1[idx_t]) if identifiable else None
            t_hc3 = (float(b_val / s_hc3) if (infer_ok and b_val is not None and s_hc3 is not None) else None)
            p_hc3 = (float(2.0 * stats.t.sf(abs(t_hc3), df=df_resid)) if t_hc3 is not None else None)
            std_b = (
                float(b_val * sd_x[idx_t - 1] / sd_y)
                if (identifiable and b_val is not None and idx_t >= 1 and sd_y > 1e-12 and sd_x[idx_t - 1] > 1e-12)
                else None
            )
            std_ci_hc3 = (
                [
                    round(float((b_val - t_crit * s_hc3) * sd_x[idx_t - 1] / sd_y), 5),
                    round(float((b_val + t_crit * s_hc3) * sd_x[idx_t - 1] / sd_y), 5),
                ]
                if (infer_ok and std_b is not None and b_val is not None and s_hc3 is not None)
                else None
            )
            terms.append({
                "term": nm,
                "identifiable": identifiable,
                "inference_available": infer_ok,
                "coef_beta": round(b_val, 6) if b_val is not None else None,
                "se_ols_classical": round(float(se_ols[idx_t]), 6) if identifiable else None,
                "se_hc3_robust": round(s_hc3, 6) if s_hc3 is not None else None,
                "se_hc1_fallback": round(s_hc1_v, 6) if s_hc1_v is not None else None,
                "ci95_hc3": [round(b_val - t_crit * s_hc3, 6), round(b_val + t_crit * s_hc3, 6)] if (b_val is not None and s_hc3 is not None) else None,
                "t_hc3": round(t_hc3, 4) if t_hc3 is not None else None,
                "p_hc3": p_hc3,
                "standardized_beta": round(std_b, 5) if std_b is not None else None,
                "standardized_ci95_hc3": std_ci_hc3,
            })

        res_shapiro_p = None
        if 3 <= n_obs <= 5000 and np.std(resid) > 0:
            try:
                res_shapiro_p = float(stats.shapiro(resid).pvalue)
            except Exception:
                res_shapiro_p = None
        res_skew = float(stats.skew(resid, bias=False)) if n_obs >= 3 and np.std(resid) > 0 else 0.0

        ranked_std = sorted(
            [t for t in terms[1:] if t["standardized_beta"] is not None],
            key=lambda d: -abs(float(d["standardized_beta"])),
        )
        return {
            "n_complete": int(n_obs),
            "design_columns_k": int(k),
            "rank": int(eff_rank),
            "rank_deficient": rank_deficient,
            "scaled_condition_number": round(cond_scaled, 3) if math.isfinite(cond_scaled) else None,
            "df_model": df_model,
            "df_resid": df_resid,
            "max_leverage": round(max_lev, 6),
            "high_leverage_count": high_lev_count,
            "near_unit_leverage_count": near_unit_lev_count,
            "hc3_stable": not hc3_unstable,
            "warnings": warnings_list,
            "r_squared": round(r2, 5),
            "adj_r_squared": round(adj_r2, 5),
            "rmse": round(math.sqrt(ss_res / n_obs), 5),
            "omnibus_test_scope": "classical_homoscedastic_ols_F",
            "term_inference_scope": "hc3_heteroskedasticity_robust_t",
            "omnibus_F": round(f_stat, 4) if f_stat is not None else None,
            "omnibus_p": f_p,
            "residual_skewness": round(res_skew, 4),
            "residual_shapiro_p": res_shapiro_p,
            "top_adjusted_predictor_by_abs_std_beta": ranked_std[0]["term"] if ranked_std else None,
            "coefficients": terms,
        }

    primary_fit = _fit_scaled_svd_ols_hc3(sub)

    # Always compute retained-vs-deduplicated sensitivity from the pre-dedup complete population!
    dedup_sensitivity_model: dict[str, Any] | None = None
    if full_analysis_dup_excess > 0 and len(pop_for_dup) > k + 2:
        pop_dedup = pop_for_dup.loc[~pop_for_dup.duplicated(subset=cols_all, keep="first")]
        if len(pop_dedup) > k + 2:
            ret_fit = primary_fit if len(sub) == len(pop_for_dup) else _fit_scaled_svd_ols_hc3(pop_for_dup)
            ded_fit = primary_fit if len(sub) == len(pop_dedup) else _fit_scaled_svd_ols_hc3(pop_dedup)
            dedup_sensitivity_model = {
                "n_retained_complete": ret_fit["n_complete"],
                "n_after_analysis_row_dedup": ded_fit["n_complete"],
                "r_squared_retained": ret_fit["r_squared"],
                "r_squared_deduplicated": ded_fit["r_squared"],
                "r_squared_abs_diff": round(abs(ret_fit["r_squared"] - ded_fit["r_squared"]), 5),
                "top_adjusted_predictor_retained": ret_fit["top_adjusted_predictor_by_abs_std_beta"],
                "top_adjusted_predictor_deduplicated": ded_fit["top_adjusted_predictor_by_abs_std_beta"],
            }

    return {
        "available": True,
        "model_type": "Column-Scaled SVD Multivariable OLS with Exact-Rank HC3 Heteroskedasticity-Robust Standard Errors",
        "independence_assumption": "Row-level CIs and HC3 SEs are conditional on assumed observation independence; replicate/deduplication sensitivity is reported explicitly.",
        "target": target_col,
        "predictors": valid_preds,
        "replicate_grain_summary": {
            "exact_analysis_row_excess_duplicates": full_analysis_dup_excess,
            "identical_predictor_mix_excess_rows": pred_dup_excess,
            "identical_predictors_with_distinct_outcomes_rows": replicate_distinct_outcome_rows,
        },
        "fit": primary_fit,
        "dedup_sensitivity": dedup_sensitivity_model,
    }


def recommend_chart(
    df: pd.DataFrame,
    audit_report: dict[str, Any],
    intent: str = "auto",
    prompt_text: str = "",
    x: str | None = None,
    y: str | None = None,
    group: str | None = None,
    facets: list[str] | None = None,
    chart_type: str | None = None,
    journal_preset: str = "double_col",
    pre_dedup_df: pd.DataFrame | None = None,
    matrix_display_mode: str = "full_square",
) -> dict[str, Any]:
    """Produce validated `chart_decision.json` specification with full multi-feature & SVD-HC3 OLS tables."""
    if chart_type and chart_type not in SUPPORTED_CHART_TYPES:
        raise ValueError(f"Unsupported chart_type '{chart_type}'. Supported: {sorted(SUPPORTED_CHART_TYPES)}")
    for role_name, col_val in (("x", x), ("y", y), ("group", group)):
        if col_val is not None and col_val not in df.columns:
            raise ValueError(f"Explicitly requested --{role_name} column '{col_val}' not found in columns {list(df.columns)}")
    if facets:
        missing_f = [f for f in facets if f not in df.columns]
        if missing_f:
            raise ValueError(f"Explicitly requested --facets {missing_f} not found in columns {list(df.columns)}")

    roles = audit_report["role_summary"]
    col_map = {cp["name"]: cp for cp in audit_report["columns"]}
    group_cols: list[str] = list(roles["categorical_group_columns"])
    prog_cols: list[str] = list(roles["ordered_progression_columns"])
    dt_cols: list[str] = list(roles["datetime_columns"])
    cont_cols: list[str] = list(roles["continuous_feature_columns"])
    pure_cont = [c for c in cont_cols if c not in prog_cols]

    prompt_hits = _match_columns_in_prompt(prompt_text, list(df.columns))
    explicit_intent = intent != "auto"

    # Never suppress group detection when a group column exists!
    chosen_group = group
    resolved_group_candidates = list(group_cols)
    if not chosen_group and resolved_group_candidates:
        for ph in prompt_hits:
            if ph in resolved_group_candidates:
                chosen_group = ph
                break
        if not chosen_group and intent != "multivariate":
            enriched = [c for c in resolved_group_candidates if c.endswith("_label")]
            if enriched:
                chosen_group = enriched[0]
            else:
                scored_g = sorted(
                    resolved_group_candidates,
                    key=lambda c: (0 if 2 <= col_map[c]["n_unique"] <= 8 else 1, col_map[c]["n_unique"]),
                )
                chosen_group = scored_g[0]

    resolved_intent = (
        intent
        if explicit_intent
        else (_infer_intent_from_prompt(prompt_text, has_group=bool(chosen_group), has_datetime=bool(dt_cols)) or "auto")
    )
    if resolved_intent == "multivariate" and not group:
        chosen_group = None

    n_groups = int(df[chosen_group].nunique(dropna=True)) if (chosen_group and chosen_group in df.columns) else 0
    scale_info = audit_report["scale_disparity"]
    range_ratio = float(scale_info["range_max_to_min_ratio"])
    iqr_ratio = float(scale_info["iqr_max_to_min_ratio"])

    max_abs_skew = 0.0
    skewed_positive_cols: list[str] = []
    marginal_non_normal_cols: list[str] = []
    tested_normal_count = 0
    untested_normality_count = 0
    bimodal_cols: list[str] = []
    for c in cont_cols:
        st = (col_map.get(c) or {}).get("stats") or {}
        sk = abs(float(st.get("skewness") or 0.0))
        max_abs_skew = max(max_abs_skew, sk)
        if sk >= 1.8 and st.get("strictly_positive"):
            skewed_positive_cols.append(c)
        if st.get("normality_tested"):
            tested_normal_count += 1
            if st.get("is_normal_p05") is False:
                marginal_non_normal_cols.append(c)
        else:
            untested_normality_count += 1
        if float(st.get("bimodality_coeff") or 0.0) >= 0.555:
            bimodal_cols.append(c)

    selected_chart = chart_type or ""
    primary_y = y
    primary_x = x
    selected_facets: list[str] = list(facets or [])
    feature_ranking: list[dict[str, Any]] = []
    grouped_long_table: list[dict[str, Any]] = []
    within_group_diag: dict[str, Any] = {}
    predictor_ranking: list[dict[str, Any]] = []
    multivar_ols: dict[str, Any] = {"available": False}
    color_by_col: str | None = None
    progression_col: str | None = None

    if not selected_chart:
        if resolved_intent == "correlation" and len(cont_cols) >= 2 and not primary_y:
            selected_chart = "annotated_correlation_heatmap"
        elif resolved_intent == "distribution" and not group and (primary_y or len(cont_cols) == 1):
            selected_chart = "univariate_distribution_diagnostic"
            primary_y = primary_y or cont_cols[0]
        elif resolved_intent == "trend" or (not explicit_intent and dt_cols and cont_cols):
            cand_x = primary_x or (dt_cols[0] if dt_cols else (prog_cols[0] if prog_cols else (cont_cols[0] if cont_cols else None)))
            cands_y = [c for c in pure_cont if c != cand_x] or [c for c in cont_cols if c != cand_x]
            if cand_x and (primary_y or cands_y):
                selected_chart = "ordered_trend_ribbon"
                primary_x = cand_x
                hint_y = [c for c in cands_y if TARGET_NAME_HINTS.search(c)]
                primary_y = primary_y or (hint_y[0] if hint_y else next((c for c in prompt_hits if c in cands_y), cands_y[0]))
            elif cont_cols:
                selected_chart = "univariate_distribution_diagnostic"
                primary_y = primary_y or cont_cols[0]
            else:
                selected_chart = "cleveland_category_counts"
                primary_x = chosen_group or str(df.columns[0])
        elif resolved_intent == "multivariate" and len(cont_cols) >= 2:
            selected_chart = "multivariate_regression_diagnostics"
        elif not cont_cols:
            selected_chart = "cleveland_category_counts"
            primary_x = primary_x or chosen_group or str(df.columns[0])
        elif chosen_group and n_groups > 8 and resolved_intent in ("auto", "comparison"):
            selected_chart = "cleveland_dot_comparison"
            primary_y = primary_y or next((c for c in prompt_hits if c in cont_cols), cont_cols[0])
        elif chosen_group and 2 <= n_groups <= 8 and resolved_intent in ("auto", "comparison", "distribution"):
            avail_feats = [c for c in (pure_cont if pure_cont else cont_cols) if c != chosen_group]
            if not avail_feats:
                selected_chart = "cleveland_category_counts"
                primary_x = chosen_group
            else:
                feature_ranking, grouped_long_table, within_group_diag = compute_grouped_feature_analysis(
                    df, chosen_group, avail_feats, col_map
                )
                ranked_names = [d["feature"] for d in feature_ranking] or avail_feats
                if primary_y and not selected_facets:
                    selected_chart = "raincloud_comparison"
                elif len(avail_feats) == 1:
                    selected_chart = "raincloud_comparison"
                    primary_y = avail_feats[0]
                elif 2 <= len(avail_feats) <= 6:
                    # Keep source-defined feature order (e.g. Bezdek Iris sepal_len, sepal_wid, petal_len, petal_wid)!
                    selected_chart = "small_multiples_grouped_comparison"
                    selected_facets = selected_facets or list(avail_feats[:6])
                    primary_y = selected_facets[0]
                else:
                    selected_chart = "multiscale_profile_and_rainclouds"
                    top_raw = [c for c in prompt_hits if c in avail_feats]
                    for rn in ranked_names:
                        if rn not in top_raw:
                            top_raw.append(rn)
                    selected_facets = selected_facets or top_raw[:3]
                    primary_y = selected_facets[0]
        elif len(cont_cols) >= 2:
            selected_chart = "multivariate_regression_diagnostics"
        else:
            selected_chart = "univariate_distribution_diagnostic"
            primary_y = primary_y or cont_cols[0]

    def _resolve_regression_target_and_tables() -> None:
        nonlocal primary_y, primary_x, progression_col, color_by_col, predictor_ranking, multivar_ols
        if not primary_y:
            dict_targets = [
                c for c in pure_cont
                if c != primary_x
                and re.search(r"\b(target|response|dependent|outcome|output|strength)\b", str((col_map.get(c) or {}).get("description", "")), re.IGNORECASE)
            ]
            hint_cont = [c for c in pure_cont if TARGET_NAME_HINTS.search(c) and c != primary_x]
            prompt_cont = [c for c in prompt_hits if c in pure_cont and c != primary_x]
            rem_pure = [c for c in pure_cont if c != primary_x]
            rem_all = [c for c in cont_cols if c != primary_x]
            if dict_targets:
                primary_y = dict_targets[-1]
            elif hint_cont:
                prompt_hints = [c for c in hint_cont if c in prompt_cont]
                primary_y = prompt_hints[-1] if prompt_hints else hint_cont[-1]
            elif prompt_cont:
                primary_y = prompt_cont[-1]
            elif rem_pure:
                primary_y = rem_pure[-1]
            else:
                primary_y = rem_all[-1]

        all_preds = [c for c in cont_cols if c != primary_y]
        predictor_ranking = _rank_predictors_for_target(df, primary_y, all_preds)
        multivar_ols = compute_multivariable_ols_diagnostics(
            df, primary_y, all_preds, roles["primary_id_columns"], pre_dedup_df=pre_dedup_df
        )
        ranked_preds = [d["feature"] for d in predictor_ranking if d.get("available")] or all_preds
        if not primary_x or primary_x == primary_y:
            non_prog_preds = [c for c in ranked_preds if c not in prog_cols]
            primary_x = non_prog_preds[0] if non_prog_preds else (ranked_preds[0] if ranked_preds else all_preds[0])
        prog_cands = [c for c in prog_cols if c not in (primary_y, primary_x)] or [
            c for c in prog_cols if c != primary_y
        ]
        if prog_cands:
            progression_col = prog_cands[0]
        other_preds = [c for c in ranked_preds if c not in (primary_x, primary_y)]
        color_by_col = chosen_group if (chosen_group and 2 <= n_groups <= 8) else (other_preds[0] if other_preds else None)

    required_features: list[str] = []

    if selected_chart in ("small_multiples_grouped_comparison", "multiscale_profile_and_rainclouds", "raincloud_comparison", "cleveland_dot_comparison"):
        if not chosen_group and group_cols:
            chosen_group = group_cols[0]
            n_groups = int(df[chosen_group].nunique(dropna=True))
        if not chosen_group or not cont_cols:
            raise ValueError(f"Chart '{selected_chart}' requires a categorical group column and >=1 continuous column.")
        avail_feats = [c for c in (pure_cont if pure_cont else cont_cols) if c != chosen_group]
        if not feature_ranking:
            feature_ranking, grouped_long_table, within_group_diag = compute_grouped_feature_analysis(
                df, chosen_group, avail_feats, col_map
            )
        if selected_chart == "small_multiples_grouped_comparison":
            if not selected_facets:
                selected_facets = list(avail_feats[:6])
            required_features = list(selected_facets)
        elif selected_chart == "multiscale_profile_and_rainclouds":
            if not selected_facets:
                selected_facets = [d["feature"] for d in feature_ranking[:3]] or avail_feats[:3]
            required_features = list(avail_feats)
        else:
            if not primary_y:
                primary_y = feature_ranking[0]["feature"] if feature_ranking else avail_feats[0]
            required_features = [primary_y]
        if not primary_y:
            primary_y = selected_facets[0] if selected_facets else avail_feats[0]

    elif selected_chart in ("multivariate_regression_diagnostics", "multivariable_adjusted_hc3_forest"):
        if len(cont_cols) < 2:
            if len(cont_cols) == 1:
                selected_chart = "univariate_distribution_diagnostic"
                primary_y = cont_cols[0]
                required_features = [primary_y]
            else:
                selected_chart = "cleveland_category_counts"
                primary_x = chosen_group or str(df.columns[0])
        else:
            _resolve_regression_target_and_tables()
            required_features = [c for c in cont_cols if c != primary_y]

    elif selected_chart == "ordered_trend_ribbon":
        primary_x = primary_x or (dt_cols[0] if dt_cols else (prog_cols[0] if prog_cols else (cont_cols[0] if cont_cols else str(df.columns[0]))))
        cands_y = [c for c in cont_cols if c != primary_x]
        if not primary_y or primary_y == primary_x:
            if cands_y:
                hint_y = [c for c in cands_y if TARGET_NAME_HINTS.search(c)]
                primary_y = hint_y[0] if hint_y else cands_y[0]
            elif primary_x in cont_cols:
                selected_chart = "univariate_distribution_diagnostic"
                primary_y = primary_x
                primary_x = None
            else:
                selected_chart = "cleveland_category_counts"
                primary_y = None
        if primary_y:
            required_features = [primary_y]

    elif selected_chart == "univariate_distribution_diagnostic":
        if not primary_y:
            if cont_cols:
                primary_y = cont_cols[0]
            else:
                selected_chart = "cleveland_category_counts"
                primary_x = chosen_group or str(df.columns[0])
        if primary_y:
            required_features = [primary_y]

    elif selected_chart == "cleveland_category_counts":
        non_id = [c for c in df.columns if c not in roles["primary_id_columns"]]
        primary_x = primary_x or chosen_group or (non_id[0] if non_id else str(df.columns[0]))

    elif selected_chart == "annotated_correlation_heatmap":
        if chosen_group and 2 <= n_groups <= 8 and cont_cols:
            avail_feats = [c for c in (pure_cont if pure_cont else cont_cols) if c != chosen_group]
            if avail_feats:
                feature_ranking, grouped_long_table, within_group_diag = compute_grouped_feature_analysis(
                    df, chosen_group, avail_feats, col_map
                )
        if len(cont_cols) < 2:
            if len(cont_cols) == 1:
                selected_chart = "univariate_distribution_diagnostic"
                primary_y = cont_cols[0]
                required_features = [primary_y]
            else:
                selected_chart = "cleveland_category_counts"
                primary_x = chosen_group or str(df.columns[0])
        else:
            required_features = list(cont_cols[:24])

    x_scale = "linear"
    prog_scale = "discrete_ordered_strata"
    if progression_col and progression_col in col_map:
        pst = col_map[progression_col].get("stats") or {}
        uvals = np.sort(df[progression_col].dropna().unique().astype(float))
        geom_ratio = float(uvals[-1] / uvals[0]) if (uvals.size >= 4 and uvals[0] > 0) else 1.0
        if uvals.size > 20 and pst.get("strictly_positive") and (abs(float(pst.get("skewness") or 0.0)) >= 1.4 or geom_ratio >= 25.0):
            prog_scale = "log10_with_raw_ticks"
    if primary_x and primary_x in skewed_positive_cols and selected_chart == "ordered_trend_ribbon":
        x_scale = "log10_with_raw_ticks"

    if within_group_diag:
        use_nonparametric = not bool(within_group_diag.get("all_within_group_normal_and_homoscedastic"))
        assumption_basis = (
            f"Within-group Shapiro-Wilk normality ({within_group_diag['group_feature_cells_normal_p05']}/"
            f"{within_group_diag['total_populated_cells']} populated cells tested & normal at p>=0.05; "
            f"untested={within_group_diag['group_feature_cells_untested']}) and Levene homoscedasticity "
            f"({within_group_diag['features_levene_homoscedastic_p05']}/{within_group_diag['total_features_evaluated']} features tested & p>=0.05)"
        )
    elif multivar_ols.get("available"):
        res_p = multivar_ols["fit"].get("residual_shapiro_p")
        use_nonparametric = bool((res_p is not None and res_p < 0.05) or max_abs_skew >= 1.0)
        assumption_basis = (
            f"Multivariable OLS residual Shapiro-Wilk p={res_p:.3e} and predictor max |skew|={max_abs_skew:.2f}"
            if res_p is not None
            else f"Predictor max |skew|={max_abs_skew:.2f}"
        )
    else:
        use_nonparametric = bool(len(marginal_non_normal_cols) > 0 or max_abs_skew >= 1.0 or untested_normality_count > 0)
        assumption_basis = (
            f"Marginal Shapiro-Wilk ({tested_normal_count - len(marginal_non_normal_cols)}/{tested_normal_count} normal, untested={untested_normality_count}) and max |skew|={max_abs_skew:.2f}"
            if tested_normal_count > 0
            else "Categorical or small-sample distribution"
        )

    rejected: list[dict[str, str]] = [
        {
            "rejected_chart": "Pie / 3D Donut Chart (饼图 / 三维环形图)",
            "reason": (
                "Variables represent continuous measurements and/or unordered experimental comparisons rather than "
                "a strict part-to-whole composition summing to 100%; angle/area encoding conceals sample size n, dispersion, and outliers."
            ),
        },
        {
            "rejected_chart": "Bare Mean Bar Chart / Truncated-Baseline Bar Chart (裸均值柱状图 / 截断零基线柱图)",
            "reason": (
                f"Dataset exhibits skewness up to |skew|={max_abs_skew:.2f} ({assumption_basis}). "
                "Bare bars conceal underlying distribution shape, while truncating any bar/histogram baseline away from zero distorts relative magnitudes."
            ),
        },
        {
            "rejected_chart": "Connected Cross-Sectional Cohort Lines / Unordered Feature Polylines (跨独立横截面组连线 / 无序特征折线)",
            "reason": (
                "Connecting unordered chemical/morphometric features or independent cross-sectional age cohorts with lines/ribbons implies continuous interpolation across non-adjacent entities. Replaced by unconnected dot-and-interval marks."
            ),
        },
        {
            "rejected_chart": "Jet / Rainbow / Uncalibrated Red-Green Palette (彩虹色图 / 红绿无亮度校准配色)",
            "reason": (
                "Rainbow colormaps create false perceptual bands and uncalibrated red-green pairs collapse in grayscale (ΔL* ~ 1.1). "
                "Replaced by an adapted luminance-separated Okabe-Ito-inspired categorical palette (min ΔL* >= 15.9 for <=4 groups + distinct marker shapes) and Cividis."
            ),
        },
    ]
    if len(cont_cols) >= 2 and (range_ratio >= 8.0 or iqr_ratio >= 6.0):
        rejected.append({
            "rejected_chart": "Single Shared-Axis Multi-Feature Plot / Dual-Y-Axis Overlay (单轴多指标混画 / 双Y轴强行叠加)",
            "reason": (
                f"Continuous variables span a {range_ratio:.1f}x range ratio (IQR ratio {iqr_ratio:.1f}x). "
                "Shared axes squash trace variables into flat lines and dual-Y axes fabricate crossovers. Resolved via sharey=False facets and standardized profiles."
            ),
        })

    recommended_preset = journal_preset
    if selected_chart in (
        "small_multiples_grouped_comparison",
        "multiscale_profile_and_rainclouds",
        "multivariate_regression_diagnostics",
        "multivariable_adjusted_hc3_forest",
        "annotated_correlation_heatmap",
        "univariate_distribution_diagnostic",
    ) and journal_preset == "single_col":
        recommended_preset = "double_col"

    rationale_map = {
        "raincloud_comparison": (
            f"Comparing continuous response '{primary_y}' across k={n_groups} groups of '{chosen_group}': "
            "Raincloud layout exposes sample size, distributional shape, median/IQR, and mean±95% CI simultaneously."
        ),
        "small_multiples_grouped_comparison": (
            f"Comparing all {len(selected_facets)} continuous measurements in source-defined order across k={n_groups} groups of '{chosen_group}' "
            f"(range ratio {range_ratio:.1f}x): Independent-scale Small Multiples (sharey=False) preserve native physical units with dedicated non-overlapping annotation bands."
        ),
        "multiscale_profile_and_rainclouds": (
            f"High-dimensional grouped dataset ({len(pure_cont or cont_cols)} continuous features across k={n_groups} groups of '{chosen_group}', "
            f"range disparity {range_ratio:.1f}x): Panel (a) displays a horizontal {len(pure_cont or cont_cols)}-row cultivar dot-and-interval standardized profile "
            f"(unconnected group estimates, pooled sample SD, zero reference, shared external cultivar key), while Panels (b)-(d) render raw-unit distributions for {selected_facets}."
        ),
        "multivariate_regression_diagnostics": (
            f"Multivariate continuous system targeting '{primary_y}' (N={len(df)}, {len(cont_cols)-1} predictors): "
            f"4-panel diagnostic combines (a) '{primary_x}' vs '{primary_y}' scatter + OLS 95% conditional-mean CI band, "
            f"(b) unconnected cross-sectional stratum points & mean±95% CI marks across distinct '{progression_col or 'secondary predictor'}' positions (with per-stratum n and omitted singleton intervals), "
            f"(c) zero-baseline probability density histogram + KDE, and (d) explicit paired-n marginal correlation forest across all {len(predictor_ranking)} predictors."
        ),
        "multivariable_adjusted_hc3_forest": (
            f"Adjusted multivariable OLS standardized & raw effect profile for '{primary_y}' across all {len(cont_cols)-1} predictors using column-scaled SVD and exact-rank HC3 robust 95% confidence intervals."
        ),
        "ordered_trend_ribbon": (
            f"Longitudinal/ordered trajectory of '{primary_y}' over '{primary_x}' (scale={x_scale}) with 95% CI ribbon and gaps at singleton nodes."
        ),
        "cleveland_dot_comparison": (
            f"High-cardinality comparison of '{primary_y}' across k={n_groups} categories of '{chosen_group}' via sorted horizontal Cleveland dot-and-interval plot."
        ),
        "annotated_correlation_heatmap": (
            f"Complete symmetric {len(cont_cols)}×{len(cont_cols)} association matrix anchored at [-1.0, +1.0] with WCAG luminance-calibrated cell text contrast."
        ),
        "univariate_distribution_diagnostic": (
            f"Univariate distribution & normality diagnostic for '{primary_y}' combining (a) zero-baseline density histogram + KDE and (b) Normal Q-Q plot."
        ),
        "cleveland_category_counts": (
            f"Categorical frequency & proportion summary for '{primary_x}' with mandatory zero-baseline count axis and exact (n, %) labels."
        ),
    }

    return {
        "recommended_chart": selected_chart,
        "selection_rationale": rationale_map.get(selected_chart, f"Selected {selected_chart}."),
        "resolved_intent": resolved_intent,
        "journal_preset": recommended_preset,
        "required_features": required_features,
        "matrix_display_mode": matrix_display_mode,
        "data_type_diagnosis": {
            "n_rows": int(len(df)),
            "n_continuous_features": len(cont_cols),
            "group_column": chosen_group,
            "n_groups": n_groups,
            "progression_columns": prog_cols,
            "datetime_columns": dt_cols,
            "max_abs_skewness": round(max_abs_skew, 4),
            "tested_marginal_normality_feature_count": tested_normal_count,
            "marginal_non_normal_feature_count": len(marginal_non_normal_cols),
            "untested_normality_feature_count": untested_normality_count,
            "within_group_normality": within_group_diag if within_group_diag else None,
            "assumption_check_basis": assumption_basis,
            "bimodal_candidate_columns": bimodal_cols,
            "cross_feature_range_ratio": round(range_ratio, 3),
            "cross_feature_iqr_ratio": round(iqr_ratio, 3),
        },
        "encoding_spec": {
            "x": primary_x,
            "y": primary_y,
            "group": chosen_group,
            "facets": selected_facets,
            "progression_x": progression_col,
            "color_by": color_by_col or chosen_group,
            "x_scale": x_scale,
            "progression_scale": prog_scale,
            "facet_share_y": False,
            "bar_or_area_zero_baseline_enforced": True,
            "palette_policy": "Adapted luminance-separated Okabe-Ito-inspired categorical palette (min ΔL* >= 15.9 for <=4 groups) + redundant marker shapes & line styles; Cividis perceptual colormap for continuous third variables.",
        },
        "statistical_overlay_spec": {
            "parametric_and_nonparametric_dual_reporting": True,
            "primary_inference_family": "nonparametric_rank_based" if use_nonparametric else "parametric_normal_theory",
            "assumption_check_basis": assumption_basis,
            "central_tendency_shown": "Both Median (IQR box center line) and Mean (point/diamond marker)",
            "error_bar_definition": "Group/stratum point intervals show two-sided 95% t-CI of the mean (Mean ± t_{0.975, n-1}·SEM; omitted when n < 2); standardized Z-profiles use pooled sample SD with pointwise 95% t-CIs; OLS bands show 95% CI of conditional mean E[Y|X]; marginal correlation CIs use Bonett-Wright (Spearman) and Fisher-z (Pearson) 95% bounds.",
            "omnibus_test": (
                "Kruskal-Wallis H test (epsilon^2) + One-way ANOVA F (eta^2)"
                if (chosen_group and n_groups >= 3)
                else ("Mann-Whitney U + Welch two-sample t-test" if (chosen_group and n_groups == 2) else "Unadjusted Pearson r & Spearman rho + Scaled-SVD Multivariable HC3 OLS")
            ),
            "multiple_comparison_correction": "Holm-Bonferroni step-down adjusted p-values across available tests (explicitly distinguishing feature-wide omnibus, within-feature pairwise, global cross-feature pairwise, and predictor-family scopes)",
            "significance_thresholds": "* p_adj < 0.05, ** p_adj < 0.01, *** p_adj < 0.001, ns >= 0.05",
        },
        "feature_group_effect_ranking": feature_ranking,
        "grouped_feature_long_table": grouped_long_table,
        "target_predictor_ranking": predictor_ranking,
        "multivariable_ols_diagnostics": multivar_ols,
        "rejected_alternatives_with_reasons": rejected,
    }


def _extract_requested_figure_stems_from_prompt(prompt_text: str) -> list[str]:
    """Detect explicit custom output figure stems requested in task/case prose (e.g. `wine_profile.png`)."""
    stems: list[str] = []
    for m in re.finditer(r"\b([a-zA-Z0-9][a-zA-Z0-9_\-]{2,48})\.(?:png|pdf|svg)\b", prompt_text):
        st = m.group(1)
        if st.lower() not in ("default_plot", "reproduced_figure", "missing", "example", "visual_contact_sheet"):
            if st not in stems:
                stems.append(st)
    return stems


def build_analysis_plan(
    case_spec: dict[str, Any],
    chosen_data: Path | None,
    dict_files: list[Path],
    cross_note: dict[str, Any],
    audit_report: dict[str, Any] | None,
    prompt_text: str,
    default_preset: str = "double_col",
    default_dedup_policy: str = "preserve_and_flag",
    cli_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate an editable `/app/work/analysis_plan.json` covering source, SQL jobs, figure jobs, and output bindings."""
    overrides = cli_overrides or {}
    prov = (audit_report or {}).get("provenance") or {}
    roles = (audit_report or {}).get("role_summary") or {}
    group_cols = roles.get("categorical_group_columns") or []
    cont_cols = roles.get("continuous_feature_columns") or []
    prog_cols = roles.get("ordered_progression_columns") or []
    dt_cols = roles.get("datetime_columns") or []
    pure_cont = [c for c in cont_cols if c not in prog_cols]

    has_group = len(group_cols) > 0
    has_dt = len(dt_cols) > 0
    intent_flags = detect_requested_intents(prompt_text, has_group=has_group, has_datetime=has_dt)
    prompt_stems = _extract_requested_figure_stems_from_prompt(prompt_text)
    primary_stem = overrides.get("figure_stem") or (prompt_stems[0] if prompt_stems else "figure_main")

    figure_jobs: list[dict[str, Any]] = []
    if overrides.get("chart_type") or (overrides.get("intent") and overrides.get("intent") != "auto"):
        figure_jobs.append({
            "job_id": "fig_primary",
            "figure_stem": primary_stem,
            "intent": overrides.get("intent") or "auto",
            "chart_type": overrides.get("chart_type"),
            "x": overrides.get("x"),
            "y": overrides.get("y"),
            "group": overrides.get("group"),
            "facets": overrides.get("facets"),
            "journal_preset": overrides.get("journal_preset") or default_preset,
            "custom_title": overrides.get("custom_title"),
            "sql_override": overrides.get("sql"),
            "dedup_policy_override": None,
            "required_features": list(pure_cont or cont_cols),
        })
    else:
        # Multi-figure planning: NEVER let a correlation-matrix mention erase grouped cultivar/species or regression plots!
        if has_group and len(cont_cols) >= 1 and (intent_flags["wants_group_comparison"] or not intent_flags["wants_correlation_matrix"] or len(pure_cont) >= 3):
            figure_jobs.append({
                "job_id": "fig_primary_grouped",
                "figure_stem": primary_stem,
                "intent": "comparison",
                "chart_type": None,
                "x": overrides.get("x"),
                "y": overrides.get("y"),
                "group": overrides.get("group"),
                "facets": overrides.get("facets"),
                "journal_preset": default_preset,
                "custom_title": None,
                "sql_override": None,
                "dedup_policy_override": None,
                "required_features": list(pure_cont or cont_cols),
            })
            if intent_flags["wants_correlation_matrix"] and len(cont_cols) >= 2:
                sec_stem = prompt_stems[1] if len(prompt_stems) >= 2 else "figure_correlation_matrix"
                figure_jobs.append({
                    "job_id": "fig_secondary_correlation_matrix",
                    "figure_stem": sec_stem,
                    "intent": "correlation",
                    "chart_type": "annotated_correlation_heatmap",
                    "x": None,
                    "y": None,
                    "group": overrides.get("group"),
                    "facets": None,
                    "journal_preset": "double_col",
                    "custom_title": None,
                    "sql_override": None,
                    "dedup_policy_override": None,
                    "required_features": list(cont_cols[:24]),
                })
        elif not has_group and len(cont_cols) >= 2:
            if intent_flags["wants_correlation_matrix"] and not intent_flags["wants_multivariate_regression"] and len(prog_cols) == 0:
                figure_jobs.append({
                    "job_id": "fig_primary_correlation_matrix",
                    "figure_stem": primary_stem,
                    "intent": "correlation",
                    "chart_type": "annotated_correlation_heatmap",
                    "x": None,
                    "y": None,
                    "group": None,
                    "facets": None,
                    "journal_preset": "double_col",
                    "custom_title": None,
                    "sql_override": None,
                    "dedup_policy_override": None,
                    "required_features": list(cont_cols[:24]),
                })
            else:
                figure_jobs.append({
                    "job_id": "fig_primary_multivariate",
                    "figure_stem": primary_stem,
                    "intent": "multivariate",
                    "chart_type": "multivariate_regression_diagnostics",
                    "x": overrides.get("x"),
                    "y": overrides.get("y"),
                    "group": None,
                    "facets": None,
                    "journal_preset": default_preset,
                    "custom_title": None,
                    "sql_override": None,
                    "dedup_policy_override": None,
                    "required_features": list(cont_cols),
                })
                if intent_flags["wants_correlation_matrix"]:
                    sec_stem = prompt_stems[1] if len(prompt_stems) >= 2 else "figure_correlation_matrix"
                    figure_jobs.append({
                        "job_id": "fig_secondary_correlation_matrix",
                        "figure_stem": sec_stem,
                        "intent": "correlation",
                        "chart_type": "annotated_correlation_heatmap",
                        "x": None,
                        "y": None,
                        "group": None,
                        "facets": None,
                        "journal_preset": "double_col",
                        "custom_title": None,
                        "sql_override": None,
                        "dedup_policy_override": None,
                        "required_features": list(cont_cols[:24]),
                    })
                if intent_flags["wants_adjusted_hc3_figure"]:
                    adj_stem = "figure_adjusted_hc3_effects"
                    figure_jobs.append({
                        "job_id": "fig_secondary_adjusted_hc3",
                        "figure_stem": adj_stem,
                        "intent": "multivariate",
                        "chart_type": "multivariable_adjusted_hc3_forest",
                        "x": None,
                        "y": overrides.get("y"),
                        "group": None,
                        "facets": None,
                        "journal_preset": default_preset,
                        "custom_title": None,
                        "sql_override": None,
                        "dedup_policy_override": None,
                        "required_features": list(cont_cols),
                    })
        else:
            figure_jobs.append({
                "job_id": "fig_primary",
                "figure_stem": primary_stem,
                "intent": "auto",
                "chart_type": None,
                "x": overrides.get("x"),
                "y": overrides.get("y"),
                "group": overrides.get("group"),
                "facets": overrides.get("facets"),
                "journal_preset": default_preset,
                "custom_title": None,
                "sql_override": None,
                "dedup_policy_override": None,
                "required_features": list(cont_cols),
            })

    sql_jobs: list[dict[str, Any]] = []
    if prov.get("executed_sql"):
        sql_jobs.append({
            "job_id": "sql_primary_extract",
            "purpose": "Deterministic ordered primary relation extraction with FK lookup verification",
            "sql": prov["executed_sql"],
        })
        sel_tbl = prov.get("selected_table")
        if sel_tbl and sel_tbl != "custom_sql_query" and group_cols and group_cols[0] in [c["name"] for c in (audit_report or {}).get("columns", []) if not c["name"].endswith("_label")]:
            g_safe = group_cols[0].replace('"', '""')
            t_safe = str(sel_tbl).replace('"', '""')
            sql_jobs.append({
                "job_id": "sql_group_counts",
                "purpose": "Verify exact per-group observation counts directly in SQLite",
                "sql": f'SELECT "{g_safe}" AS group_key, COUNT(*) AS n_rows FROM "{t_safe}" GROUP BY "{g_safe}" ORDER BY "{g_safe}" ASC',
            })

    units_map = {cp["name"]: cp["unit"] for cp in (audit_report or {}).get("columns", [])}
    return sanitize_for_strict_json({
        "plan_version": "5.0",
        "case_id": case_spec["case_id"],
        "source": {
            "path": str(chosen_data) if chosen_data else None,
            "kind": prov.get("source_kind"),
            "sha256": prov.get("source_sha256"),
            "selected_table": prov.get("selected_table"),
            "referenced_tables": prov.get("referenced_tables", []),
            "row_grain": prov.get("row_grain"),
            "declared_primary_keys": prov.get("declared_primary_keys", []),
            "executed_sql": prov.get("executed_sql"),
            "dictionary_files": [str(p) for p in dict_files],
            "companion_snapshots": cross_note.get("companion_snapshots", []),
        },
        "dedup_policy": overrides.get("dedup_policy") or default_dedup_policy,
        "column_roles": {
            "primary_id_columns": roles.get("primary_id_columns", []),
            "categorical_group_columns": group_cols,
            "ordered_progression_columns": prog_cols,
            "datetime_columns": dt_cols,
            "continuous_feature_columns": cont_cols,
            "units": units_map,
        },
        "detected_intents": intent_flags,
        "sql_jobs": sql_jobs,
        "figure_jobs": figure_jobs,
        "required_contract_keys": case_spec.get("required_keys", []),
    })


def main() -> int:
    ap = argparse.ArgumentParser(description="Recommend publication-ready scientific chart & multi-figure plan v5")
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--table", type=str, default=None)
    ap.add_argument("--sql", type=str, default=None)
    ap.add_argument("--dict-file", type=Path, action="append", default=[])
    ap.add_argument("--intent", choices=["auto", "comparison", "distribution", "correlation", "trend", "multivariate"], default="auto")
    ap.add_argument("--prompt", type=str, default="")
    ap.add_argument("--x", type=str, default=None)
    ap.add_argument("--y", type=str, default=None)
    ap.add_argument("--group", type=str, default=None)
    ap.add_argument("--facets", type=str, default=None, help="Comma-separated facet feature names")
    ap.add_argument("--chart-type", type=str, default=None)
    ap.add_argument("--journal-preset", choices=["single_col", "one_half_col", "double_col"], default="double_col")
    ap.add_argument("--dedup-policy", choices=["preserve_and_flag", "drop_exact", "drop_feature_duplicates"], default="preserve_and_flag")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()

    raw_df, prov = load_scientific_dataset(args.data, table=args.table, sql=args.sql, dict_paths=args.dict_file)
    clean_df, audit_rep, pre_dedup_df = profile_and_clean_dataframe_with_pre_dedup(
        raw_df, prov, dedup_policy=args.dedup_policy
    )
    facet_list = [s.strip() for s in args.facets.split(",") if s.strip()] if args.facets else None
    decision = recommend_chart(
        clean_df,
        audit_rep,
        intent=args.intent,
        prompt_text=args.prompt,
        x=args.x,
        y=args.y,
        group=args.group,
        facets=facet_list,
        chart_type=args.chart_type,
        journal_preset=args.journal_preset,
        pre_dedup_df=pre_dedup_df,
    )
    if args.out:
        atomic_write_json(args.out, decision)
    print(json.dumps(sanitize_for_strict_json(decision), ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
