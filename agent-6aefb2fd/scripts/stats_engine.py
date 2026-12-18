#!/usr/bin/env python3
"""Stage 3 Statistical Inference, Cohort Descriptor & Model Comparison Engine (v5.0).

Implements Codex v3 P0/P1 statistical & cohort architecture:
1. Shared `read_cleaned_analytical_table(work_dir)` consuming Stage 1 mappings + Stage 2
   `cleaned_dtype_overrides` so Stage 1 artifacts remain 100% immutable.
2. Explicit per-facet `cohort_descriptors` (`n`, `group_counts`, `singleton_groups`, `absent_groups`,
   `row_digest`, `cohort_metric_id`) consumed by Stage 4 and verified by `consistency_verifier.py`.
3. Estimand-matched group contrasts: raw-unit mean differences + 95% CIs, Hodges-Lehmann median
   shifts + rank CIs, signed Hedges' `g`, signed rank-biserial `r_rb`, probability of superiority,
   and Holm + Tukey-Kramer / Games-Howell / tie-corrected Dunn post-hoc families.
4. Strict sensitivity parity: enforces identical tested groups and test family (never silently
   switching Welch ANOVA -> Kruskal-Wallis) and recomputes BH-FDR across the comparable family.
5. Seeded bootstrap 95% CIs for Spearman `rho`, configurable correlation budget with explicit
   disclosure, and within-group correlation / Simpson's-paradox sign-reversal detection.
6. Scaled-SVD multivariable OLS: unified rank, null-space estimability, honest `None` inference on
   aliased/exact-fit/unit-leverage cases, Cook's distance & internally studentized residuals with
   1-based row locators, CR1 composition-cluster robust SEs, and 5-fold composition-grouped CV
   comparing raw-age OLS vs. `log(age)` OLS vs. `log(age) * water_binder_ratio` OLS.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import warnings
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats

from contract_guard import atomic_write_json, inspect_case_contract, sanitize_json_value, utc_now_iso

PURE_ASCII_METRIC_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")


def safe_metric_token(label: str) -> str:
    s = str(label).strip()
    if s and PURE_ASCII_METRIC_TOKEN_RE.match(s):
        return s
    ascii_head = re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_")
    h6 = hashlib.sha1(s.encode("utf-8")).hexdigest()[:6]
    return f"{ascii_head}_{h6}" if ascii_head else f"id_{h6}"


def format_num(val: float | int | None, digits: int = 4) -> str:
    if val is None:
        return "NA"
    if isinstance(val, bool):
        return str(val)
    if isinstance(val, int):
        return f"{val}"
    f = float(val)
    if not math.isfinite(f):
        return "NA"
    if abs(f) > 0 and abs(f) < 1e-4:
        return f"{f:.2e}"
    return f"{f:.{digits}f}"


def format_pval(p: float | None) -> str:
    if p is None:
        return "NA"
    pf = float(p)
    if not math.isfinite(pf):
        return "NA"
    if pf < 1e-4:
        return f"{pf:.2e}"
    return f"{pf:.4f}"


def clean_group_label_str(val: Any) -> str:
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return ""
    s = str(val).strip()
    m = re.match(r"^([+-]?\d+)\.0+$", s)
    if m:
        return m.group(1)
    return s


def row_locator_digest(indices: list[int] | np.ndarray) -> str:
    arr = sorted(int(x) for x in indices)
    raw = json.dumps(arr, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def read_typed_stage_csv(
    csv_path: Path,
    field_mappings: list[dict[str, Any]],
    dtype_overrides: dict[str, str] | None = None,
    group_column: str | None = None,
) -> pd.DataFrame:
    """Shared typed CSV reader respecting Stage 2 `cleaned_dtype_overrides` without mutating Stage 1."""
    try:
        if not csv_path.is_file() or csv_path.stat().st_size <= 2:
            return pd.DataFrame()
        df = pd.read_csv(csv_path, dtype=str, keep_default_na=False)
    except (pd.errors.EmptyDataError, OSError):
        return pd.DataFrame()
    if df.empty and len(df.columns) == 0:
        return df

    dtype_map = {str(m["canonical_name"]): str(m.get("inferred_dtype", "")) for m in field_mappings if isinstance(m, dict) and "canonical_name" in m}
    if isinstance(dtype_overrides, dict):
        for k, v in dtype_overrides.items():
            dtype_map[str(k)] = str(v)

    for col in list(df.columns):
        s = df[col]
        if col in ("_orig_row_index", "_source_line_1based", "_source_end_line_1based"):
            df[col] = pd.to_numeric(s, errors="coerce").fillna(0).astype(int)
        elif col.startswith("_is_") or col.startswith("_has_") or col.startswith("_imputed_"):
            df[col] = s.str.lower().isin({"true", "1", "yes"})
        elif col == group_column or dtype_map.get(col) in {"string", "categorical", "object", "id"}:
            if col == group_column:
                df[col] = s.map(lambda x: np.nan if x == "" else clean_group_label_str(x))
            else:
                df[col] = s.map(lambda x: np.nan if x == "" else x)
        elif "float" in dtype_map.get(col, "") or "int" in dtype_map.get(col, ""):
            df[col] = pd.to_numeric(s.replace("", np.nan), errors="coerce")
        else:
            df[col] = s.map(lambda x: np.nan if x == "" else x)
    return df


def read_cleaned_analytical_table(work_dir: Path) -> tuple[pd.DataFrame, dict[str, Any], dict[str, Any]]:
    """Authoritative Stage 2 -> Stage 3/4 table loader."""
    s1_meta = json.loads((work_dir / "stage1" / "stage1_field_alignment.json").read_text(encoding="utf-8"))
    s2_meta = json.loads((work_dir / "stage2" / "stage2_cleaning_ledger.json").read_text(encoding="utf-8"))
    roles = s2_meta.get("roles_inferred", {})
    overrides = s2_meta.get("cleaned_dtype_overrides", {})
    df = read_typed_stage_csv(
        work_dir / "stage2" / "cleaned_data.csv",
        s1_meta.get("field_mappings", []),
        dtype_overrides=overrides,
        group_column=roles.get("group_column"),
    )
    return df, s1_meta, s2_meta


class CanonicalMetricRegistry:
    def __init__(self, case_id: Any) -> None:
        self.case_id = case_id
        self.metrics: dict[str, dict[str, Any]] = {}

    def register(
        self,
        metric_id: str,
        value: int | float | None,
        formatted: str,
        label: str,
        stage: str,
        unit: str = "",
        sample_n: int | None = None,
    ) -> None:
        if value is None or (isinstance(value, float) and not math.isfinite(value)):
            return
        self.metrics[metric_id] = {
            "value": int(value) if isinstance(value, int) and not isinstance(value, bool) else float(value),
            "formatted": str(formatted),
            "label": label,
            "unit": unit,
            "stage": stage,
            "sample_n": sample_n,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "generated_at": utc_now_iso(),
            "metric_count": len(self.metrics),
            "metrics": sanitize_json_value(self.metrics),
        }


def adjust_pvalues_bh(pvals: list[float]) -> list[float]:
    m = len(pvals)
    if m == 0:
        return []
    arr = np.asarray([p if math.isfinite(float(p)) else 1.0 for p in pvals], dtype=float)
    order = np.argsort(arr)
    ranked = arr[order]
    adj = np.empty(m, dtype=float)
    running_min = 1.0
    for i in range(m - 1, -1, -1):
        val = ranked[i] * m / (i + 1)
        running_min = min(running_min, val)
        adj[i] = min(1.0, max(0.0, running_min))
    out = np.empty(m, dtype=float)
    out[order] = adj
    return out.tolist()


def adjust_pvalues_holm(pvals: list[float]) -> list[float]:
    m = len(pvals)
    if m == 0:
        return []
    arr = np.asarray([p if math.isfinite(float(p)) else 1.0 for p in pvals], dtype=float)
    order = np.argsort(arr)
    ranked = arr[order]
    adj = np.empty(m, dtype=float)
    running_max = 0.0
    for i in range(m):
        val = ranked[i] * (m - i)
        running_max = max(running_max, val)
        adj[i] = min(1.0, max(0.0, running_max))
    out = np.empty(m, dtype=float)
    out[order] = adj
    return out.tolist()


def welch_oneway_anova(groups: list[np.ndarray]) -> tuple[float, float, float, float] | None:
    k = len(groups)
    if k < 2:
        return None
    ns = np.array([len(g) for g in groups], dtype=float)
    if np.any(ns < 2):
        return None
    means = np.array([float(np.mean(g)) for g in groups], dtype=float)
    vars_ = np.array([float(np.var(g, ddof=1)) for g in groups], dtype=float)
    if np.any(vars_ <= 1e-15):
        return None
    ws = ns / vars_
    w_sum = float(np.sum(ws))
    xbar_w = float(np.sum(ws * means) / w_sum)
    term = float(np.sum(((1.0 - ws / w_sum) ** 2) / (ns - 1.0)))
    denom = 1.0 + (2.0 * (k - 2.0) / (k * k - 1.0)) * term
    if denom <= 0:
        return None
    f_stat = float((np.sum(ws * ((means - xbar_w) ** 2)) / (k - 1.0)) / denom)
    df1 = float(k - 1)
    lam = (3.0 * term) / (k * k - 1.0)
    if lam <= 0:
        return None
    df2 = float(1.0 / lam)
    pval = float(stats.f.sf(f_stat, df1, df2))
    return (f_stat, pval, df1, df2) if math.isfinite(pval) else None


def hedges_g(x: np.ndarray, y: np.ndarray) -> float:
    nx, ny = len(x), len(y)
    if nx < 2 or ny < 2:
        return 0.0
    vx, vy = float(np.var(x, ddof=1)), float(np.var(y, ddof=1))
    pooled_sd = math.sqrt(((nx - 1) * vx + (ny - 1) * vy) / max(1, nx + ny - 2))
    if pooled_sd <= 1e-15:
        return 0.0
    d = (float(np.mean(x)) - float(np.mean(y))) / pooled_sd
    df = nx + ny - 2
    j_corr = 1.0 - (3.0 / (4.0 * df - 1.0)) if df > 2 else 1.0
    return float(d * j_corr)


def fisher_z_ci(r: float, n: int) -> tuple[float | None, float | None]:
    if n <= 3 or not math.isfinite(r):
        return None, None
    rc = max(-0.999999, min(0.999999, float(r)))
    z = 0.5 * math.log((1.0 + rc) / (1.0 - rc))
    se = 1.0 / math.sqrt(n - 3)
    lo_z, hi_z = z - 1.959964 * se, z + 1.959964 * se
    return float(math.tanh(lo_z)), float(math.tanh(hi_z))


def spearman_bootstrap_ci(
    vx: np.ndarray,
    vy: np.ndarray,
    cluster_ids: np.ndarray | None = None,
    n_boot: int = 300,
    seed: int = 20260404,
) -> tuple[float | None, float | None, str]:
    """Deterministic seeded resampling 95% CI for Spearman rank correlation (observation or cluster grain)."""
    n = len(vx)
    if n < 6:
        return None, None, "unavailable_n_lt_6"
    rng = np.random.default_rng(seed)
    boot_rhos: list[float] = []

    use_clusters = False
    uniq_clusters: np.ndarray = np.array([])
    cluster_to_idx: list[np.ndarray] = []
    if cluster_ids is not None and len(cluster_ids) == n:
        uniq_clusters, inv = np.unique(cluster_ids.astype(str), return_inverse=True)
        if 6 <= len(uniq_clusters) < n:
            use_clusters = True
            cluster_to_idx = [np.where(inv == ci)[0] for ci in range(len(uniq_clusters))]

    if not use_clusters:
        idx_mat = rng.integers(0, n, size=(n_boot, n))
        bx_mat = vx[idx_mat]
        by_mat = vy[idx_mat]
        valid_rows = (np.ptp(bx_mat, axis=1) > 1e-15) & (np.ptp(by_mat, axis=1) > 1e-15)
        if int(np.sum(valid_rows)) >= max(30, n_boot // 3):
            rx_mat = stats.rankdata(bx_mat[valid_rows], method="average", axis=1)
            ry_mat = stats.rankdata(by_mat[valid_rows], method="average", axis=1)
            rx_c = rx_mat - np.mean(rx_mat, axis=1, keepdims=True)
            ry_c = ry_mat - np.mean(ry_mat, axis=1, keepdims=True)
            denom_v = np.sqrt(np.sum(rx_c * rx_c, axis=1) * np.sum(ry_c * ry_c, axis=1))
            ok_d = denom_v > 1e-15
            if int(np.sum(ok_d)) >= max(30, n_boot // 3):
                rhos_vec = np.sum(rx_c[ok_d] * ry_c[ok_d], axis=1) / denom_v[ok_d]
                lo, hi = np.percentile(rhos_vec, [2.5, 97.5])
                return float(lo), float(hi), "observation_percentile_bootstrap"
        return None, None, "unavailable_degenerate_bootstrap_resamples"

    for _ in range(n_boot):
        sampled_c = rng.integers(0, len(cluster_to_idx), size=len(cluster_to_idx))
        b_idx = np.concatenate([cluster_to_idx[c] for c in sampled_c])
        bx = vx[b_idx]
        by = vy[b_idx]
        if float(np.ptp(bx)) <= 1e-15 or float(np.ptp(by)) <= 1e-15:
            continue
        rx = stats.rankdata(bx, method="average")
        ry = stats.rankdata(by, method="average")
        rx_c = rx - np.mean(rx)
        ry_c = ry - np.mean(ry)
        denom = math.sqrt(float(np.sum(rx_c * rx_c) * np.sum(ry_c * ry_c)))
        if denom > 1e-15:
            boot_rhos.append(float(np.sum(rx_c * ry_c) / denom))

    if len(boot_rhos) < max(30, n_boot // 3):
        return None, None, "unavailable_degenerate_bootstrap_resamples"
    lo, hi = np.percentile(np.asarray(boot_rhos, dtype=float), [2.5, 97.5])
    grain = "cluster_percentile_bootstrap" if use_clusters else "observation_percentile_bootstrap"
    return float(lo), float(hi), grain


def _compute_pairwise_contrasts(
    grouped_arrays: list[tuple[str, np.ndarray]],
    selected_omnibus: str,
    equal_var: bool,
    requested_posthoc: str = "auto",
    unit: str = "",
) -> tuple[list[dict[str, Any]], str]:
    """Compute estimand-matched pairwise contrasts with raw-unit CIs, signed rank effects, Holm & family post-hoc."""
    k = len(grouped_arrays)
    all_concat = np.concatenate([a for _, a in grouped_arrays])
    total_n = len(all_concat)
    is_parametric = selected_omnibus in {"Student two-sample t-test", "Welch unequal-variance t-test", "One-way ANOVA", "Welch heteroskedastic One-way ANOVA"}

    # Precompute pooled within-group MSE for Tukey-Kramer & global ranks for tie-corrected Dunn
    df_within = max(1, total_n - k)
    ss_within = float(sum(np.sum((a - float(np.mean(a))) ** 2) for _, a in grouped_arrays))
    ms_within = ss_within / df_within if df_within > 0 else 0.0

    pooled_ranks = stats.rankdata(all_concat, method="average")
    _, tie_counts = np.unique(all_concat, return_counts=True)
    tie_term = float(np.sum(tie_counts ** 3 - tie_counts))
    group_mean_ranks: list[float] = []
    offset = 0
    for _, arr in grouped_arrays:
        group_mean_ranks.append(float(np.mean(pooled_ranks[offset : offset + len(arr)])))
        offset += len(arr)

    req_ph = requested_posthoc.strip().lower() if requested_posthoc else "auto"
    if k == 2:
        family_label = "single_two_group_contrast"
    elif req_ph in {"tukey", "tukey_kramer"}:
        family_label = "tukey_kramer_studentized_range"
    elif req_ph == "games_howell":
        family_label = "games_howell_welch_studentized_range"
    elif req_ph == "dunn":
        family_label = "dunn_tie_corrected_holm"
    elif req_ph == "holm":
        family_label = "holm_step_down"
    else:
        if selected_omnibus == "One-way ANOVA":
            family_label = "tukey_kramer_and_holm"
        elif selected_omnibus == "Welch heteroskedastic One-way ANOVA":
            family_label = "games_howell_and_holm"
        else:
            family_label = "dunn_tie_corrected_and_mwu_holm"

    entries: list[dict[str, Any]] = []
    holm_base_pvals: list[float] = []
    dunn_raw_pvals: list[float] = []

    for i in range(k):
        for j in range(i + 1, k):
            gi, xi = grouped_arrays[i]
            gj, xj = grouped_arrays[j]
            ni, nj = len(xi), len(xj)
            mi, mj = float(np.mean(xi)), float(np.mean(xj))
            vi, vj = float(np.var(xi, ddof=1)), float(np.var(xj, ddof=1))
            mean_diff = mi - mj

            # Welch & pooled mean-difference 95% CIs
            se_welch = math.sqrt(max(0.0, vi / ni + vj / nj))
            if vi / ni + vj / nj > 1e-18:
                df_w = ((vi / ni + vj / nj) ** 2) / (((vi / ni) ** 2) / max(1, ni - 1) + ((vj / nj) ** 2) / max(1, nj - 1))
            else:
                df_w = float(ni + nj - 2)
            s2_pool = ((ni - 1) * vi + (nj - 1) * vj) / max(1, ni + nj - 2)
            se_eq = math.sqrt(max(0.0, s2_pool * (1.0 / ni + 1.0 / nj)))
            df_eq = float(ni + nj - 2)

            use_eq = bool(equal_var and selected_omnibus in {"Student two-sample t-test", "One-way ANOVA"})
            se_diff = se_eq if use_eq else se_welch
            df_diff = df_eq if use_eq else df_w
            t_crit = float(stats.t.ppf(0.975, max(1.0, df_diff)))
            mean_ci_lo = float(mean_diff - t_crit * se_diff) if se_diff > 0 else mean_diff
            mean_ci_hi = float(mean_diff + t_crit * se_diff) if se_diff > 0 else mean_diff

            # Directed rank-biserial effect & Hodges-Lehmann median shift (gi minus gj)
            hl_shift: float | None = None
            hl_ci_lo: float | None = None
            hl_ci_hi: float | None = None
            if ni * nj <= 250_000:
                pdiffs = (xi[:, None] - xj[None, :]).ravel()
                u_greater = float(np.sum(pdiffs > 0) + 0.5 * np.sum(pdiffs == 0))
                pdiffs_sorted = np.sort(pdiffs)
                hl_shift = float(np.median(pdiffs_sorted))
                mu_u = 0.5 * ni * nj
                sd_u = math.sqrt(ni * nj * (ni + nj + 1.0) / 12.0)
                k_lo = max(0, int(math.floor(mu_u - 1.959964 * sd_u)))
                k_hi = min(len(pdiffs_sorted) - 1, max(0, int(math.ceil(mu_u + 1.959964 * sd_u)) - 1))
                hl_ci_lo, hl_ci_hi = float(pdiffs_sorted[k_lo]), float(pdiffs_sorted[k_hi])
            else:
                u_st_tmp, _ = stats.mannwhitneyu(xi, xj, alternative="two-sided")
                u_greater = float(u_st_tmp)
                hl_shift = float(np.median(xi) - np.median(xj))
            prob_sup = u_greater / (ni * nj)
            signed_r_rb = float(2.0 * prob_sup - 1.0)
            g_signed = hedges_g(xi, xj)

            # Pairwise hypothesis test p-values
            zero_pair_spread = float(np.ptp(np.concatenate([xi, xj]))) <= 1e-15
            if zero_pair_spread:
                pw_raw_p = 1.0
                pw_stat = 0.0
                pw_method = "degenerate_identical_values"
            elif is_parametric:
                st_t, p_t = stats.ttest_ind(xi, xj, equal_var=use_eq)
                pw_stat = float(st_t)
                pw_raw_p = float(p_t) if math.isfinite(float(p_t)) else 1.0
                pw_method = "Student two-sample t-test" if use_eq else "Welch two-sample t-test"
            else:
                st_u, p_u = stats.mannwhitneyu(xi, xj, alternative="two-sided")
                pw_stat = float(st_u)
                pw_raw_p = float(p_u) if math.isfinite(float(p_u)) else 1.0
                pw_method = "Mann-Whitney U two-sided test"
            holm_base_pvals.append(pw_raw_p)

            # Tukey-Kramer & Games-Howell simultaneous p-values (when k >= 3)
            tukey_p: float | None = None
            games_howell_p: float | None = None
            if k >= 3 and not zero_pair_spread:
                try:
                    if ms_within > 1e-18:
                        se_tk = math.sqrt(0.5 * ms_within * (1.0 / ni + 1.0 / nj))
                        q_tk = abs(mean_diff) / se_tk
                        tp = float(stats.studentized_range.sf(q_tk, k, df_within))
                        tukey_p = tp if math.isfinite(tp) else None
                except Exception:
                    tukey_p = None
                try:
                    if se_welch > 1e-18 and df_w >= 2.0:
                        q_gh = abs(mean_diff) / (se_welch / math.sqrt(2.0))
                        ghp = float(stats.studentized_range.sf(q_gh, k, df_w))
                        games_howell_p = ghp if math.isfinite(ghp) else None
                except Exception:
                    games_howell_p = None

            # Tie-corrected Dunn test
            sigma2_dunn = ((total_n * (total_n + 1.0) / 12.0) - (tie_term / (12.0 * max(1.0, total_n - 1.0)))) * (1.0 / ni + 1.0 / nj)
            if sigma2_dunn > 1e-15 and not zero_pair_spread:
                z_dunn = (group_mean_ranks[i] - group_mean_ranks[j]) / math.sqrt(sigma2_dunn)
                p_dunn = float(2.0 * stats.norm.sf(abs(z_dunn)))
            else:
                z_dunn, p_dunn = 0.0, 1.0
            dunn_raw_pvals.append(p_dunn)

            estimand_desc = (
                f"Mean difference ({gi} - {gj}) in {unit or 'raw units'}"
                if is_parametric
                else f"Distributional dominance P({gi}>{gj})+0.5P(=) & Hodges-Lehmann shift ({gi} - {gj}) in {unit or 'raw units'} (location shift assumes similar shapes)"
            )

            entries.append(
                {
                    "pair": f"{gi} vs {gj}",
                    "group_a": gi,
                    "group_b": gj,
                    "n_a": ni,
                    "n_b": nj,
                    "pairwise_test": pw_method,
                    "estimand": estimand_desc,
                    "unit": unit,
                    "statistic": pw_stat,
                    "raw_p": pw_raw_p,
                    "mean_diff": mean_diff,
                    "mean_diff_ci95": [mean_ci_lo, mean_ci_hi],
                    "hodges_lehmann_median_diff": hl_shift,
                    "hodges_lehmann_ci95": [hl_ci_lo, hl_ci_hi] if hl_ci_lo is not None else None,
                    "hedges_g": g_signed,
                    "signed_rank_biserial_r": signed_r_rb,
                    "prob_superiority_a_gt_b": prob_sup,
                    "tukey_kramer_adj_p": tukey_p,
                    "games_howell_adj_p": games_howell_p,
                    "dunn_z": z_dunn,
                    "dunn_raw_p": p_dunn,
                }
            )

    holm_adj = adjust_pvalues_holm(holm_base_pvals)
    dunn_holm_adj = adjust_pvalues_holm(dunn_raw_pvals)
    for ent, hp, dhp in zip(entries, holm_adj, dunn_holm_adj):
        ent["holm_adj_p"] = hp
        ent["dunn_holm_adj_p"] = dhp
        if req_ph in {"tukey", "tukey_kramer"} and ent["tukey_kramer_adj_p"] is not None:
            ent["primary_adj_p"] = ent["tukey_kramer_adj_p"]
            ent["primary_posthoc_method"] = "Tukey-Kramer"
        elif req_ph == "games_howell" and ent["games_howell_adj_p"] is not None:
            ent["primary_adj_p"] = ent["games_howell_adj_p"]
            ent["primary_posthoc_method"] = "Games-Howell"
        elif req_ph == "dunn":
            ent["primary_adj_p"] = dhp
            ent["primary_posthoc_method"] = "Dunn (tie-corrected, Holm)"
        elif req_ph == "holm" or k == 2:
            ent["primary_adj_p"] = hp
            ent["primary_posthoc_method"] = f"{ent['pairwise_test']} + Holm" if k > 2 else ent["pairwise_test"]
        else:
            if selected_omnibus == "One-way ANOVA" and ent["tukey_kramer_adj_p"] is not None:
                ent["primary_adj_p"] = ent["tukey_kramer_adj_p"]
                ent["primary_posthoc_method"] = "Tukey-Kramer"
            elif selected_omnibus == "Welch heteroskedastic One-way ANOVA" and ent["games_howell_adj_p"] is not None:
                ent["primary_adj_p"] = ent["games_howell_adj_p"]
                ent["primary_posthoc_method"] = "Games-Howell"
            elif not is_parametric and k >= 3:
                ent["primary_adj_p"] = dhp
                ent["primary_posthoc_method"] = "Dunn (tie-corrected, Holm)"
            else:
                ent["primary_adj_p"] = hp
                ent["primary_posthoc_method"] = f"{ent['pairwise_test']} + Holm"

    return entries, family_label


def eval_exact_selected_group_test(
    selected_test: str,
    expected_groups: list[str],
    subset_grouped: dict[str, np.ndarray],
) -> dict[str, Any]:
    """Evaluate sensitivity subset strictly on the IDENTICAL tested groups and IDENTICAL test method."""
    missing_or_tiny = [g for g in expected_groups if g not in subset_grouped or len(subset_grouped[g]) < 2]
    if missing_or_tiny:
        return {
            "comparison_available": False,
            "unavailable_reason": f"tested_group_dropped_below_n2:{missing_or_tiny}",
        }

    arrays_only = [subset_grouped[g] for g in expected_groups]
    if float(np.ptp(np.concatenate(arrays_only))) <= 1e-15:
        return {
            "comparison_available": False,
            "unavailable_reason": "zero_variance_across_groups_after_trimming",
        }

    k = len(arrays_only)
    total_n = int(sum(len(a) for a in arrays_only))
    try:
        if selected_test == "Student two-sample t-test" and k == 2:
            st, p = stats.ttest_ind(arrays_only[0], arrays_only[1], equal_var=True)
            eff = hedges_g(arrays_only[0], arrays_only[1])
        elif selected_test == "Welch unequal-variance t-test" and k == 2:
            if any(float(np.var(a, ddof=1)) <= 1e-15 for a in arrays_only):
                return {"comparison_available": False, "unavailable_reason": "welch_t_zero_within_group_variance"}
            st, p = stats.ttest_ind(arrays_only[0], arrays_only[1], equal_var=False)
            eff = hedges_g(arrays_only[0], arrays_only[1])
        elif selected_test == "Mann-Whitney U test" and k == 2:
            x1_s, x2_s = arrays_only[0], arrays_only[1]
            u_st, p = stats.mannwhitneyu(x1_s, x2_s, alternative="two-sided")
            st = float(u_st)
            pdiffs_s = (x1_s[:, None] - x2_s[None, :]).ravel() if len(x1_s) * len(x2_s) <= 250_000 else None
            u_gt_s = float(np.sum(pdiffs_s > 0) + 0.5 * np.sum(pdiffs_s == 0)) if pdiffs_s is not None else float(u_st)
            eff = float(2.0 * (u_gt_s / (len(x1_s) * len(x2_s))) - 1.0)
        elif selected_test == "One-way ANOVA" and k >= 3:
            grand_m = float(np.mean(np.concatenate(arrays_only)))
            ss_b = float(sum(len(a) * ((float(np.mean(a)) - grand_m) ** 2) for a in arrays_only))
            ss_t = float(sum(np.sum((a - grand_m) ** 2) for a in arrays_only))
            st, p = stats.f_oneway(*arrays_only)
            eff = ss_b / ss_t if ss_t > 0 else 0.0
        elif selected_test == "Welch heteroskedastic One-way ANOVA" and k >= 3:
            # NEVER silently fall back to Kruskal-Wallis!
            w = welch_oneway_anova(arrays_only)
            if w is None:
                return {"comparison_available": False, "unavailable_reason": "welch_anova_zero_within_group_variance_after_trimming"}
            grand_m = float(np.mean(np.concatenate(arrays_only)))
            ss_b = float(sum(len(a) * ((float(np.mean(a)) - grand_m) ** 2) for a in arrays_only))
            ss_t = float(sum(np.sum((a - grand_m) ** 2) for a in arrays_only))
            st, p = w[0], w[1]
            eff = ss_b / ss_t if ss_t > 0 else 0.0
        elif selected_test == "Kruskal-Wallis H-test" and k >= 3:
            st, p = stats.kruskal(*arrays_only)
            eps2 = float(st) / ((total_n * total_n - 1.0) / (total_n + 1.0)) if total_n > k else 0.0
            eff = float(min(1.0, max(0.0, eps2)))
        else:
            return {"comparison_available": False, "unavailable_reason": f"unsupported_test_group_arity:{selected_test}_k={k}"}
    except Exception as exc:
        return {"comparison_available": False, "unavailable_reason": f"numerical_exception:{exc}"}

    if not math.isfinite(float(p)):
        return {"comparison_available": False, "unavailable_reason": "non_finite_pvalue"}

    return {
        "comparison_available": True,
        "unavailable_reason": None,
        "subset_n": total_n,
        "included_group_sizes": {g: int(len(subset_grouped[g])) for g in expected_groups},
        "subset_statistic": float(st),
        "subset_raw_p": float(p),
        "subset_effect_size": float(eff),
    }


def _scaled_svd_fit(X_design: np.ndarray, y: np.ndarray) -> dict[str, Any]:
    """Consistent column-norm-scaled SVD solver returning unified rank, null-space estimability, `(X'X)+`, and leverage `h`."""
    n, m = X_design.shape
    col_norms = np.linalg.norm(X_design, axis=0)
    col_norms_safe = np.where(col_norms > 1e-15, col_norms, 1.0)
    X_scaled = X_design / col_norms_safe
    U, s_vals, Vt = np.linalg.svd(X_scaled, full_matrices=False)
    s0 = float(s_vals[0]) if len(s_vals) > 0 else 0.0
    tol = max(n, m) * np.finfo(float).eps * max(1.0, s0) * 16.0
    eff_rank = int(np.sum(s_vals > tol))

    U_r = U[:, :eff_rank]
    s_r = s_vals[:eff_rank]
    Vt_r = Vt[:eff_rank, :]
    V_null = Vt[eff_rank:, :]

    if eff_rank > 0:
        beta_scaled = Vt_r.T @ ((U_r.T @ y) / s_r)
        beta = beta_scaled / col_norms_safe
        xtx_pinv_scaled = (Vt_r.T * (1.0 / (s_r ** 2))) @ Vt_r
        xtx_inv = xtx_pinv_scaled / np.outer(col_norms_safe, col_norms_safe)
        hat_diag = np.sum(U_r ** 2, axis=1)
    else:
        beta = np.zeros(m, dtype=float)
        xtx_inv = np.zeros((m, m), dtype=float)
        hat_diag = np.zeros(n, dtype=float)

    identifiable = []
    for j in range(m):
        if col_norms[j] <= 1e-15:
            identifiable.append(False)
        elif eff_rank == m:
            identifiable.append(True)
        else:
            null_proj = float(np.linalg.norm(V_null[:, j])) if V_null.shape[0] > 0 else 0.0
            identifiable.append(null_proj <= 1e-5)

    return {
        "beta": beta,
        "eff_rank": eff_rank,
        "rank_deficient": eff_rank < m,
        "identifiable": identifiable,
        "xtx_inv": xtx_inv,
        "hat_diag": hat_diag,
        "singular_values_scaled": s_vals.tolist(),
    }


def ols_regression_with_diagnostics(
    df: pd.DataFrame,
    target_col: str,
    predictor_cols: list[str],
    id_cols: list[str] | None = None,
    strata_age_col: str | None = None,
    unit_map: dict[str, str] | None = None,
    include_model_comparison: bool = True,
) -> dict[str, Any] | None:
    """Multivariable OLS with scaled-SVD rank/leverage, Cook's D, studentized residuals, CR1 cluster SEs, and grouped CV."""
    candidate_preds = [c for c in predictor_cols if c != target_col and c in df.columns]
    if not candidate_preds or target_col not in df.columns:
        return None

    sub_cols = [target_col] + candidate_preds
    num_block = df[sub_cols].apply(pd.to_numeric, errors="coerce").replace([np.inf, -np.inf], np.nan)
    valid_mask = num_block.notna().all(axis=1)
    sub = num_block.loc[valid_mask]
    n = int(len(sub))
    if n < 4:
        return None

    # Filter constant predictors on the complete-case cohort (recording zero-variance exclusions explicitly)
    dropped_constant_preds: list[str] = []
    used_preds: list[str] = []
    for c in candidate_preds:
        if float(sub[c].std(ddof=1)) > 1e-12:
            used_preds.append(c)
        else:
            dropped_constant_preds.append(c)
    if not used_preds:
        return None

    y = sub[target_col].to_numpy(dtype=float)
    y_std = float(np.std(y, ddof=1))
    if y_std <= 1e-12:
        return None

    X_use = sub[used_preds].to_numpy(dtype=float)
    p = len(used_preds)
    X_design = np.column_stack([np.ones(n, dtype=float), X_use])

    svd_res = _scaled_svd_fit(X_design, y)
    beta = svd_res["beta"]
    eff_rank = int(svd_res["eff_rank"])
    rank_deficient = bool(svd_res["rank_deficient"])
    identifiable_flags: list[bool] = svd_res["identifiable"]
    xtx_inv = svd_res["xtx_inv"]
    hat_diag = svd_res["hat_diag"]

    df_model = max(1, eff_rank - 1)
    df_resid = n - eff_rank
    y_hat = X_design @ beta
    resid = y - y_hat

    ss_res = float(np.sum(resid ** 2))
    ss_tot = float(np.sum((y - np.mean(y)) ** 2))
    r2 = max(0.0, min(1.0, 1.0 - ss_res / ss_tot)) if ss_tot > 0 else 0.0
    adj_r2 = (1.0 - (1.0 - r2) * (n - 1) / df_resid) if df_resid >= 1 else None
    in_sample_rmse = math.sqrt(ss_res / n)
    in_sample_mae = float(np.mean(np.abs(resid)))

    # Exact-fit and unit-leverage honesty (NEVER publish synthetic F=1e12 or p=0!)
    exact_fit = bool(df_resid < 1 or ss_res <= 1e-22 * max(1.0, ss_tot))
    max_leverage = float(np.max(hat_diag)) if len(hat_diag) else 0.0
    unit_leverage_mask = hat_diag >= (1.0 - 1e-8)
    has_unit_leverage = bool(np.any(unit_leverage_mask))

    ms_res = (ss_res / df_resid) if (not exact_fit and df_resid >= 1) else 0.0
    if exact_fit or df_model < 1 or ms_res <= 1e-24:
        f_stat: float | None = None
        f_pval: float | None = None
        inference_unavailable_reason: str | None = "exact_zero_residual_fit_or_zero_residual_df"
    else:
        ms_reg = max(0.0, ss_tot - ss_res) / df_model
        f_stat = float(ms_reg / ms_res)
        f_pval = float(stats.f.sf(f_stat, df_model, df_resid))
        inference_unavailable_reason = None

    se_ols = np.sqrt(np.maximum(0.0, np.diag(xtx_inv) * ms_res)) if not exact_fit else np.full(p + 1, np.nan)
    hc3_unavailable_reason: str | None = None
    if exact_fit:
        se_hc3 = np.full(p + 1, np.nan)
        hc3_unavailable_reason = "exact_zero_residual_fit"
        se_mode = "unavailable_exact_fit"
    elif has_unit_leverage:
        se_hc3 = np.full(p + 1, np.nan)
        hc3_unavailable_reason = f"undefined_hc3_unit_leverage_row_present (max_h={max_leverage:.6f}, count={int(np.sum(unit_leverage_mask))})"
        se_mode = "OLS_classical_fallback_due_to_unit_leverage"
    else:
        hc3_weights = (resid / (1.0 - hat_diag)) ** 2
        meat = (X_design * hc3_weights[:, None]).T @ X_design
        cov_hc3 = xtx_inv @ meat @ xtx_inv
        se_hc3 = np.sqrt(np.maximum(0.0, np.diag(cov_hc3)))
        se_mode = "HC3_heteroskedasticity_robust"

    # Koenker-Breusch-Pagan studentized heteroskedasticity LM test
    bp_lm_stat: float | None = None
    bp_lm_pval: float | None = None
    if not exact_fit and df_model >= 1:
        e2 = resid ** 2
        e2_tot = float(np.sum((e2 - np.mean(e2)) ** 2))
        if e2_tot > 1e-18:
            svd_e2 = _scaled_svd_fit(X_design, e2)
            e2_res = float(np.sum((e2 - X_design @ svd_e2["beta"]) ** 2))
            r2_e2 = max(0.0, min(1.0, 1.0 - e2_res / e2_tot))
            bp_lm_stat = float(n * r2_e2)
            bp_lm_pval = float(stats.chi2.sf(bp_lm_stat, df_model))

    # VIFs (None for aliased/collinear terms with R_j^2 -> 1)
    x_use_stds = np.std(X_use, axis=0, ddof=1)
    vifs: dict[str, float | None] = {}
    for j, pname in enumerate(used_preds):
        if p == 1:
            vifs[pname] = 1.0
        else:
            other_x = np.column_stack([np.ones(n), np.delete(X_use, j, axis=1)])
            svd_j = _scaled_svd_fit(other_x, X_use[:, j])
            rj_res = float(np.sum((X_use[:, j] - other_x @ svd_j["beta"]) ** 2))
            rj_tot = float(np.sum((X_use[:, j] - np.mean(X_use[:, j])) ** 2))
            r2_j = 1.0 - rj_res / rj_tot if rj_tot > 0 else 0.0
            vifs[pname] = None if (1.0 - r2_j) <= 1e-10 else float(1.0 / (1.0 - r2_j))

    t_crit = float(stats.t.ppf(0.975, df_resid)) if df_resid >= 1 else 0.0
    coef_table: list[dict[str, Any]] = []
    for idx_c, cname in enumerate(["(Intercept)"] + used_preds):
        is_ident = bool(identifiable_flags[idx_c])
        b_val = float(beta[idx_c]) if is_ident else None
        if (not is_ident) or exact_fit or df_resid < 1:
            reason_unavail = "aliased_collinear_term" if not is_ident else "exact_zero_residual_fit"
            coef_table.append(
                {
                    "term": cname,
                    "metric_token": safe_metric_token(cname),
                    "identifiable": is_ident,
                    "inference_unavailable_reason": reason_unavail,
                    "estimate": b_val,
                    "se_ols": None,
                    "se_hc3": None,
                    "se_primary": None,
                    "t_stat": None,
                    "p_val": None,
                    "ci95_low": None,
                    "ci95_high": None,
                    "std_beta": None,
                    "std_ci95_half": None,
                    "vif": None if idx_c == 0 else vifs.get(cname),
                }
            )
            continue

        se_ols_v = float(se_ols[idx_c])
        se_hc3_v = None if has_unit_leverage else float(se_hc3[idx_c])
        se_use = se_ols_v if se_hc3_v is None else se_hc3_v
        if se_use <= 1e-18:
            t_val, p_val, ci_lo, ci_hi = None, None, None, None
        else:
            t_val = float(b_val / se_use)
            p_val = float(2.0 * stats.t.sf(abs(t_val), df_resid))
            ci_lo = float(b_val - t_crit * se_use)
            ci_hi = float(b_val + t_crit * se_use)

        if idx_c == 0:
            std_beta, std_ci_half = None, None
        else:
            scale_factor = float(x_use_stds[idx_c - 1] / y_std)
            std_beta = float(b_val * scale_factor)
            std_ci_half = float(t_crit * se_use * scale_factor) if se_use > 1e-18 else None

        coef_table.append(
            {
                "term": cname,
                "metric_token": safe_metric_token(cname),
                "identifiable": True,
                "inference_unavailable_reason": None,
                "estimate": b_val,
                "se_ols": se_ols_v,
                "se_hc3": se_hc3_v,
                "se_primary": se_use,
                "t_stat": t_val,
                "p_val": p_val,
                "ci95_low": ci_lo,
                "ci95_high": ci_hi,
                "std_beta": std_beta,
                "std_ci95_half": std_ci_half,
                "vif": None if idx_c == 0 else vifs.get(cname),
            }
        )

    # Internally studentized residuals, leverage & Cook's distance with 1-based row locators
    orig_indices = (
        [int(x) for x in df.loc[valid_mask, "_orig_row_index"].tolist()]
        if "_orig_row_index" in df.columns
        else np.flatnonzero(valid_mask.to_numpy()).tolist()
    )
    rec_ids = (
        [str(x) for x in df.loc[valid_mask, id_cols[0]].tolist()]
        if id_cols and id_cols[0] in df.columns
        else [None] * n
    )

    stud_resids_list: list[float | None] = []
    cooks_d_list: list[float | None] = []
    obs_diag_records: list[dict[str, Any]] = []
    if not exact_fit and ms_res > 1e-24:
        for i_obs in range(n):
            hi = float(hat_diag[i_obs])
            ei = float(resid[i_obs])
            if hi >= 1.0 - 1e-8:
                sr_i, cd_i = None, None
            else:
                sr_i = float(ei / math.sqrt(ms_res * (1.0 - hi)))
                cd_i = float(((ei ** 2) / (max(1, eff_rank) * ms_res)) * (hi / ((1.0 - hi) ** 2)))
            stud_resids_list.append(sr_i)
            cooks_d_list.append(cd_i)
            obs_diag_records.append(
                {
                    "orig_row_index_0based": orig_indices[i_obs],
                    "row_number_1based": orig_indices[i_obs] + 1,
                    "record_id": rec_ids[i_obs],
                    "leverage": hi,
                    "residual": ei,
                    "internally_studentized_residual": sr_i,
                    "cooks_distance": cd_i,
                }
            )

    cooks_valid = [r["cooks_distance"] for r in obs_diag_records if r["cooks_distance"] is not None]
    stud_valid = [abs(r["internally_studentized_residual"]) for r in obs_diag_records if r["internally_studentized_residual"] is not None]
    cooks_thresh = 4.0 / n
    top_influential = sorted(
        obs_diag_records,
        key=lambda r: (
            r["cooks_distance"] is not None,
            r["cooks_distance"] if r["cooks_distance"] is not None else -1.0,
            r["leverage"],
        ),
        reverse=True,
    )[:10]

    influence_diagnostics = {
        "max_leverage": max_leverage,
        "high_leverage_threshold_2p_over_n": float(2.0 * eff_rank / n),
        "n_high_leverage_2p_over_n": int(np.sum(hat_diag > (2.0 * eff_rank / n))),
        "unit_leverage_rows_1based": [orig_indices[i] + 1 for i in np.where(unit_leverage_mask)[0]],
        "cooks_distance_threshold_4_over_n": cooks_thresh,
        "max_cooks_distance": float(max(cooks_valid)) if cooks_valid else None,
        "n_influential_cooks_gt_4_over_n": sum(1 for v in cooks_valid if v > cooks_thresh),
        "max_abs_internally_studentized_residual": float(max(stud_valid)) if stud_valid else None,
        "top_influential_observations": top_influential,
    }

    resid_shapiro_stat: float | None = None
    resid_shapiro_p: float | None = None
    if not exact_fit and 3 <= n <= 5000 and float(np.std(resid, ddof=1)) > 1e-15:
        try:
            with warnings.catch_warnings(), np.errstate(divide="ignore", invalid="ignore"):
                warnings.simplefilter("ignore", RuntimeWarning)
                sw, sp = stats.shapiro(resid)
            if math.isfinite(float(sw)) and math.isfinite(float(sp)):
                resid_shapiro_stat, resid_shapiro_p = float(sw), float(sp)
        except Exception:
            pass

    # Detect progression/age column for composition clustering & log-age CV model comparison
    age_col = strata_age_col if (strata_age_col and strata_age_col in used_preds) else None
    if not age_col:
        for c in used_preds:
            if re.search(r"(?:^|[^a-z])(?:age|days?|curing)(?:$|[^a-z])|^agedays?$", c.lower()):
                age_col = c
                break

    comp_cols = [c for c in used_preds if c != age_col] if age_col else []
    cluster_inference: dict[str, Any] | None = None
    model_comparison: dict[str, Any] | None = None

    if include_model_comparison and comp_cols and age_col:
        comp_tuples = [
            tuple(float(v) for v in row)
            for row in sub[comp_cols].to_numpy(dtype=float)
        ]
        uniq_comps: dict[tuple[float, ...], int] = {}
        comp_ids = np.empty(n, dtype=int)
        for i_r, ct in enumerate(comp_tuples):
            if ct not in uniq_comps:
                uniq_comps[ct] = len(uniq_comps)
            comp_ids[i_r] = uniq_comps[ct]
        n_clusters = len(uniq_comps)

        # CR1 Mix-Composition Cluster-Robust SEs (when repeated compositions across ages exist and G >= 10)
        if not exact_fit and not rank_deficient and 10 <= n_clusters < n:
            c_cr1 = (n_clusters / (n_clusters - 1.0)) * ((n - 1.0) / max(1.0, n - eff_rank))
            meat_cl = np.zeros((p + 1, p + 1), dtype=float)
            for cid_v in range(n_clusters):
                m_c = comp_ids == cid_v
                score_g = X_design[m_c].T @ resid[m_c]
                meat_cl += np.outer(score_g, score_g)
            cov_cr1 = xtx_inv @ (c_cr1 * meat_cl) @ xtx_inv
            se_cr1 = np.sqrt(np.maximum(0.0, np.diag(cov_cr1)))
            t_cl_crit = float(stats.t.ppf(0.975, n_clusters - 1))
            cl_terms: list[dict[str, Any]] = []
            for idx_c, cname in enumerate(used_preds, start=1):
                b_v = float(beta[idx_c])
                se_v = float(se_cr1[idx_c])
                t_v = b_v / se_v if se_v > 1e-18 else None
                p_v = float(2.0 * stats.t.sf(abs(t_v), n_clusters - 1)) if t_v is not None else None
                cl_terms.append(
                    {
                        "term": cname,
                        "estimate": b_v,
                        "se_cr1_cluster": se_v,
                        "t_stat_cluster": t_v,
                        "p_val_cluster": p_v,
                        "ci95_cluster": [float(b_v - t_cl_crit * se_v), float(b_v + t_cl_crit * se_v)] if se_v > 1e-18 else None,
                    }
                )
            cluster_inference = {
                "cluster_definition": f"Exact mix composition across {comp_cols} (excluding {age_col} & {target_col})",
                "n_observations": n,
                "n_composition_clusters": n_clusters,
                "df_cluster": n_clusters - 1,
                "estimator": "CR1_cluster_robust_sandwich",
                "terms": cl_terms,
            }

        # Candidate Model Comparison on Positive-Age Complete Cases with Identical Composition-Grouped CV Folds
        age_vals = sub[age_col].to_numpy(dtype=float)
        if bool(np.all(age_vals > 0)) and n_clusters >= 5:
            k_folds = min(5, n_clusters)
            # Assign entire composition clusters deterministically so NO mix composition crosses folds!
            cluster_sizes = np.bincount(comp_ids, minlength=n_clusters)
            ordered_clusters = np.argsort(-cluster_sizes, kind="mergesort")
            cluster_fold = np.zeros(n_clusters, dtype=int)
            fold_loads = [0] * k_folds
            for cid_ord in ordered_clusters:
                best_f = int(np.argmin(fold_loads))
                cluster_fold[cid_ord] = best_f
                fold_loads[best_f] += int(cluster_sizes[cid_ord])
            obs_fold = cluster_fold[comp_ids]

            # Verify zero composition leakage across folds
            leakage_check = all(
                len(set(comp_ids[obs_fold == f]) & set(comp_ids[obs_fold != f])) == 0 for f in range(k_folds)
            )

            log_age = np.log(age_vals)

            # Identify water, cement, and supplemental cementitious binder columns (slag, fly_ash) if present
            water_col = next((c for c in comp_cols if "water" in c.lower()), None)
            cement_col = next((c for c in comp_cols if "cement" in c.lower()), None)
            scm_cols = [c for c in comp_cols if c != cement_col and any(k in c.lower() for k in ("slag", "fly_ash", "ash", "pozzolan", "silica_fume"))]

            ratio_audit: dict[str, Any] | None = None
            wb_ratio_valid = False
            wb_ratio = np.zeros(n, dtype=float)
            if water_col and cement_col:
                w_arr = sub[water_col].to_numpy(dtype=float)
                c_arr = sub[cement_col].to_numpy(dtype=float)
                total_binder_cols = [cement_col] + scm_cols
                b_arr = np.sum(sub[total_binder_cols].to_numpy(dtype=float), axis=1)
                undef_wc = int(np.sum(c_arr <= 1e-12))
                undef_wb = int(np.sum(b_arr <= 1e-12))
                u_map = unit_map or {}
                ratio_audit = {
                    "water_column": water_col,
                    "water_unit": u_map.get(water_col, "same_mass_per_volume_as_binder"),
                    "water_cement_ratio_definition": f"{water_col} / {cement_col} (Portland cement denominator only)",
                    "water_cement_undefined_zero_denom_rows": undef_wc,
                    "water_cement_mean": float(np.mean(w_arr[c_arr > 1e-12] / c_arr[c_arr > 1e-12])) if undef_wc < n else None,
                    "water_total_binder_ratio_definition": f"{water_col} / ({' + '.join(total_binder_cols)}) (total cementitious binder denominator)",
                    "total_binder_columns": total_binder_cols,
                    "water_total_binder_undefined_zero_denom_rows": undef_wb,
                    "water_total_binder_mean": float(np.mean(w_arr[b_arr > 1e-12] / b_arr[b_arr > 1e-12])) if undef_wb < n else None,
                }
                if undef_wb == 0:
                    wb_ratio = w_arr / b_arr
                    wb_ratio_valid = float(np.std(wb_ratio, ddof=1)) > 1e-12

            def _eval_candidate_spec(spec_name: str, desc: str, X_cand: np.ndarray, term_names: list[str]) -> dict[str, Any]:
                fit_full = _scaled_svd_fit(X_cand, y)
                yhat_full = X_cand @ fit_full["beta"]
                res_full = y - yhat_full
                ss_r = float(np.sum(res_full ** 2))
                r2_c = max(0.0, min(1.0, 1.0 - ss_r / ss_tot)) if ss_tot > 0 else 0.0
                dfr_c = n - int(fit_full["eff_rank"])
                adj_r2_c = (1.0 - (1.0 - r2_c) * (n - 1) / dfr_c) if dfr_c >= 1 else None
                ins_rmse = math.sqrt(ss_r / n)
                ins_mae = float(np.mean(np.abs(res_full)))

                oof_preds = np.full(n,np.nan,dtype=float)
                audit=[]
                for f_i in range(k_folds):
                    tr,te = obs_fold!=f_i,obs_fold==f_i
                    f_tr = _scaled_svd_fit(X_cand[tr],y[tr])
                    rank=int(f_tr["eff_rank"])
                    overlap=len(set(comp_ids[tr]) & set(comp_ids[te]))
                    supported=rank==X_cand.shape[1] and overlap==0 and te.any()
                    if supported:
                        oof_preds[te] = X_cand[te] @ f_tr["beta"]
                    audit.append(dict(fold=f_i+1,n_train=int(tr.sum()),n_test=int(te.sum()),
                        train_rank=rank,parameters=X_cand.shape[1],group_overlap=overlap,
                        rmse=math.sqrt(float(np.mean((y[te]-oof_preds[te])**2))) if supported else None))
                ok=bool(np.isfinite(oof_preds).all() and leakage_check)
                oof_err = y - oof_preds
                cv_rmse = math.sqrt(float(np.mean(oof_err ** 2))) if ok else None
                cv_mae = float(np.mean(np.abs(oof_err))) if ok else None
                return {
                    "model_id": spec_name,
                    "description": desc,
                    "terms": term_names,
                    "n": n,
                    "rank": int(fit_full["eff_rank"]),
                    "in_sample_r2": r2_c,
                    "in_sample_adj_r2": adj_r2_c,
                    "in_sample_rmse": ins_rmse,
                    "in_sample_mae": ins_mae,
                    "held_out_cv_rmse": cv_rmse,
                    "held_out_cv_mae": cv_mae,
                    "folds": audit,
                    "cv_status": "complete" if ok else "unavailable: check fold rank, group separation and finite predictions",
                    "held_out_predictions": [float(p) if np.isfinite(p) else None for p in oof_preds],
                }

            X_comp_mat = sub[comp_cols].to_numpy(dtype=float)
            cand_models = [
                _eval_candidate_spec(
                    "reference_linear_age_ols",
                    f"Reference linear specification with raw {age_col}",
                    X_design,
                    ["(Intercept)"] + used_preds,
                ),
                _eval_candidate_spec(
                    "log_age_ols",
                    f"Log-transformed curing age ln({age_col}) with identical mix predictors",
                    np.column_stack([np.ones(n, dtype=float), X_comp_mat, log_age]),
                    ["(Intercept)"] + comp_cols + [f"ln({age_col})"],
                ),
            ]
            if wb_ratio_valid:
                cand_models.append(
                    _eval_candidate_spec(
                        "log_age_x_water_total_binder_ols",
                        f"ln({age_col}) + water/total_binder + ln({age_col}) * (water/total_binder) interaction",
                        np.column_stack([np.ones(n, dtype=float), X_comp_mat, log_age, wb_ratio, log_age * wb_ratio]),
                        ["(Intercept)"] + comp_cols + [f"ln({age_col})", "water_total_binder_ratio", f"ln({age_col}):water_total_binder_ratio"],
                    )
                )

            eligible=[q for q in cand_models if q["held_out_cv_rmse"] is not None]
            age_levels=len(np.unique(age_vals))
            comparable=len(eligible)>=2 and age_levels>=3
            best_cv=min(eligible,key=lambda z:z["held_out_cv_rmse"]) if comparable else None
            raw_score,log_score=(m["held_out_cv_rmse"] for m in cand_models[:2])
            reason = ("Only two age levels: linear and log age span the same main-effect space."
                      if age_levels<3 else "Fewer than two models have full-rank training in every fold."
                      if not comparable else "Selection and evaluation reuse folds. Report as internal validation, not external performance.")
            model_comparison = {
                "cohort_n": n,
                "age_column": age_col,
                "observed_age_domain": [float(np.min(age_vals)), float(np.max(age_vals))],
                "cv_folds": k_folds,
                "cv_grouping": f"Grouped by mix composition ({n_clusters} distinct compositions across {comp_cols}); zero_composition_fold_leakage={leakage_check}",
                "zero_composition_fold_leakage": leakage_check,
                "selection_rule": "minimum_held_out_composition_grouped_cv_rmse",
                "selected_best_cv_model": best_cv["model_id"] if best_cv else None,
                "selection_note": reason,
                "held_out_index": {"source_index_col":"_orig_row_index","feature_columns":comp_cols,
                    "source_index":orig_indices,"fold":(obs_fold+1).tolist(),"composition":comp_ids.tolist(),
                    "prediction_order":"same order as source_index; join to cleaned_dataset.csv, not line numbers"},
                "cv_rmse_delta_log_vs_linear": (float(log_score-raw_score)
                    if raw_score is not None and log_score is not None and age_levels>=3 else None),
                "water_binder_ratio_audit": ratio_audit,
                "models": cand_models,
                "interpretation_scope_note": (
                    f"Conditional observational associations within observed mix domain and {age_col} in "
                    f"[{float(np.min(age_vals)):g}, {float(np.max(age_vals)):g}]; do not extrapolate beyond observed curing ages or mix proportions."
                ),
            }

    return {
        "target": target_col,
        "predictors": used_preds,
        "dropped_constant_predictors": dropped_constant_preds,
        "n": n,
        "fitted_orig_row_indices": orig_indices,
        "fitted_row_digest": row_locator_digest(orig_indices),
        "rank": eff_rank,
        "rank_deficient": rank_deficient,
        "exact_fit": exact_fit,
        "inference_unavailable_reason": inference_unavailable_reason,
        "hc3_unavailable_reason": hc3_unavailable_reason,
        "max_leverage": max_leverage,
        "df_model": int(df_model),
        "df_resid": int(df_resid),
        "r2": float(r2),
        "adj_r2": float(adj_r2) if adj_r2 is not None else None,
        "rmse": float(in_sample_rmse),
        "in_sample_rmse": float(in_sample_rmse),
        "mae": float(in_sample_mae),
        "in_sample_mae": float(in_sample_mae),
        "classical_f_stat": f_stat,
        "classical_f_pval": f_pval,
        "residual_shapiro_w": resid_shapiro_stat,
        "residual_shapiro_p": resid_shapiro_p,
        "bp_heteroskedasticity_lm": bp_lm_stat,
        "bp_heteroskedasticity_p": bp_lm_pval,
        "se_type_primary": se_mode,
        "coefficients": coef_table,
        "influence_diagnostics": influence_diagnostics,
        "internally_studentized_residuals": stud_resids_list,
        "composition_cluster_robust_inference": cluster_inference,
        "model_comparison": model_comparison,
    }


def compute_cross_sectional_strata(
    df: pd.DataFrame, strata_col: str, target_col: str
) -> tuple[dict[str, Any] | None, list[int]]:
    cols = [strata_col, target_col]
    num_sub = df[cols].apply(pd.to_numeric, errors="coerce").replace([np.inf, -np.inf], np.nan)
    mask = num_sub.notna().all(axis=1)
    sub = num_sub.loc[mask]
    if len(sub) < 4:
        return None, []
    orig_ids = [int(x) for x in df.loc[sub.index, "_orig_row_index"].tolist()] if "_orig_row_index" in df.columns else list(range(len(sub)))
    levels_summary: list[dict[str, Any]] = []
    kw_arrays: list[np.ndarray] = []
    for sval, gdf in sub.groupby(strata_col, sort=True):
        arr = gdf[target_col].to_numpy(dtype=float)
        gn = int(len(arr))
        gm = float(np.mean(arr))
        gmed = float(np.median(arr))
        gq25, gq75 = [float(x) for x in np.percentile(arr, [25, 75])]
        if gn >= 2:
            gsd = float(np.std(arr, ddof=1))
            gse = gsd / math.sqrt(gn)
            t_c = float(stats.t.ppf(0.975, gn - 1))
            ci_lo, ci_hi = float(gm - t_c * gse), float(gm + t_c * gse)
            kw_arrays.append(arr)
        else:
            gsd, ci_lo, ci_hi = None, None, None
        s_lbl = clean_group_label_str(sval)
        levels_summary.append(
            {
                "stratum": s_lbl,
                "stratum_numeric": float(sval),
                "n": gn,
                "singleton_node": gn < 2,
                "mean": gm,
                "sd": gsd,
                "ci95_low": ci_lo,
                "ci95_high": ci_hi,
                "median": gmed,
                "iqr": float(gq75 - gq25),
                "min": float(np.min(arr)),
                "max": float(np.max(arr)),
            }
        )
    kw_h, kw_p = (None, None)
    if len(kw_arrays) >= 2 and float(np.ptp(np.concatenate(kw_arrays))) > 1e-15:
        h_v, p_v = stats.kruskal(*kw_arrays)
        kw_h, kw_p = float(h_v), float(p_v)
    sr, sp = stats.spearmanr(sub[strata_col].to_numpy(dtype=float), sub[target_col].to_numpy(dtype=float))
    youngest = levels_summary[0]
    oldest = levels_summary[-1]
    return (
        {
            "strata_column": strata_col,
            "target_column": target_col,
            "design": "cross_sectional_unadjusted_across_observations",
            "total_n": int(len(sub)),
            "row_digest": row_locator_digest(orig_ids),
            "k_levels": len(levels_summary),
            "singleton_levels_count": sum(1 for x in levels_summary if x["singleton_node"]),
            "youngest_stratum": {"stratum": youngest["stratum"], "n": youngest["n"], "mean": youngest["mean"], "ci95": [youngest["ci95_low"], youngest["ci95_high"]]},
            "oldest_stratum": {"stratum": oldest["stratum"], "n": oldest["n"], "mean": oldest["mean"], "ci95": [oldest["ci95_low"], oldest["ci95_high"]]},
            "kruskal_h_non_singleton": kw_h,
            "kruskal_p_non_singleton": kw_p,
            "spearman_trend_rho": float(sr) if math.isfinite(float(sr)) else None,
            "spearman_trend_p": float(sp) if math.isfinite(float(sp)) else None,
            "levels": levels_summary,
        },
        orig_ids,
    )


def run_stage3_stats_infer(
    case_path: Path | None,
    work_dir: Path,
    plan: dict[str, Any],
) -> dict[str, Any]:
    s3_dir = work_dir / "stage3"
    s3_dir.mkdir(parents=True, exist_ok=True)

    spec = inspect_case_contract(case_path)
    df, s1_meta, s2_meta = read_cleaned_analytical_table(work_dir)
    unit_map = {m["canonical_name"]: m.get("unit", "") for m in s1_meta.get("field_mappings", [])}

    reg = CanonicalMetricRegistry(spec["case_id"])
    raw_n = int(s2_meta["raw_row_count"])
    dropped_n = int(s2_meta["total_dropped_n"])
    cleaned_n = int(len(df))
    cleaned_orig_ids = [int(x) for x in df["_orig_row_index"].tolist()] if "_orig_row_index" in df.columns else list(range(cleaned_n))

    reg.register("row.raw_n", raw_n, str(raw_n), "Raw ingested row count", "ingest_align", "rows", raw_n)
    reg.register("row.dropped_n", dropped_n, str(dropped_n), "Total rows dropped in cleaning", "clean_audit", "rows", raw_n)
    reg.register("row.cleaned_n", cleaned_n, str(cleaned_n), "Cleaned analytical row count", "clean_audit", "rows", cleaned_n)

    for st in s2_meta.get("steps", []):
        sid = st["step_id"]
        dn = int(st["dropped_n"])
        an = int(st["after_n"])
        reg.register(f"clean.{sid}.dropped_n", dn, str(dn), f"Dropped rows in {sid}", "clean_audit", "rows")
        reg.register(f"clean.{sid}.after_n", an, str(an), f"Remaining rows after {sid}", "clean_audit", "rows")

    dup_grain = s2_meta.get("duplicate_grain_analysis", {})
    dup_clusters_n = int(dup_grain.get("exact_observation_clusters", 0))
    dup_excess_n = int(dup_grain.get("exact_observation_excess_rows", 0))
    dup_member_n = int(dup_grain.get("exact_observation_member_rows", 0))
    pred_conf_n = int(dup_grain.get("same_predictor_outcome_disagreements", {}).get("conflict_clusters", 0))
    reg.register("row.feature_replicate_clusters_n", dup_clusters_n, str(dup_clusters_n), "Exact observation duplicate clusters", "clean_audit", "clusters")
    reg.register("row.feature_replicate_excess_n", dup_excess_n, str(dup_excess_n), "Excess feature-identical rows", "clean_audit", "rows")
    reg.register("row.feature_replicate_member_n", dup_member_n, str(dup_member_n), "Total rows in duplicate clusters", "clean_audit", "rows")
    reg.register("row.same_predictor_conflict_clusters_n", pred_conf_n, str(pred_conf_n), "Same-predictor outcome disagreement clusters", "clean_audit", "clusters")

    roles = s2_meta.get("roles_inferred", {})
    forced_task_type = str(plan.get("task_type") or roles.get("task_type") or "").strip().lower()
    group_col: str | None = roles.get("group_column")
    if group_col and group_col not in df.columns:
        group_col = None
    target_col: str | None = roles.get("target_column")
    if target_col and target_col not in df.columns:
        target_col = None
    strata_col: str | None = roles.get("strata_column")
    if strata_col and strata_col not in df.columns:
        strata_col = None
    cluster_cols: list[str] = [c for c in roles.get("cluster_columns", []) if c in df.columns]

    # Honor explicit task_type reliably!
    if forced_task_type == "descriptive":
        group_col = None
        target_col = None
    elif forced_task_type == "grouped" and not plan.get("target_column"):
        target_col = None
    elif forced_task_type == "regression" and not plan.get("group_column"):
        group_col = None

    if group_col:
        df[group_col] = df[group_col].map(lambda v: np.nan if pd.isna(v) else clean_group_label_str(v))

    stage2_eligible_cols = [c for c in roles.get("stage2_eligible_columns", roles.get("numeric_features", [])) if c in df.columns and not c.startswith("_")]
    cohort_descriptors: dict[str, dict[str, Any]] = {
        "cleaned_table": {
            "cohort_id": "cleaned_table",
            "cohort_metric_id": "row.cleaned_n",
            "n": cleaned_n,
            "row_digest": row_locator_digest(cleaned_orig_ids),
        },
        "quality.stage2_columns": {
            "cohort_id": "quality.stage2_columns",
            "cohort_metric_id": "row.cleaned_n",
            "n": cleaned_n,
            "eligible_columns": stage2_eligible_cols,
            "row_digest": row_locator_digest(cleaned_orig_ids),
        },
    }

    num_cols: list[str] = []
    skipped_columns: list[dict[str, Any]] = []
    exceptions: list[dict[str, Any]] = []

    if cleaned_n == 0:
        exceptions.append(
            {"stage": "stats_infer", "code": "EMPTY_ANALYTICAL_TABLE", "severity": "error", "detail": "Cleaned table has 0 rows; inferential statistics skipped."}
        )

    for c in roles.get("numeric_features", []):
        if c not in df.columns or c.startswith("_"):
            continue
        s = pd.to_numeric(df[c], errors="coerce").replace([np.inf, -np.inf], np.nan).dropna()
        if len(s) == 0:
            skipped_columns.append({"column": c, "reason": "all_null"})
            continue
        if len(s) < 2:
            skipped_columns.append({"column": c, "reason": "n_lt_2"})
            continue
        if float(s.std(ddof=1)) <= 1e-15:
            skipped_columns.append({"column": c, "reason": "zero_variance", "constant_value": float(s.iloc[0])})
            exceptions.append(
                {
                    "stage": "stats_infer",
                    "code": "ZERO_VARIANCE_COLUMN_SKIPPED",
                    "severity": "info",
                    "detail": f"Column '{c}' has zero variance (constant={float(s.iloc[0])}); excluded from division-dependent tests.",
                }
            )
            continue
        df[c] = pd.to_numeric(df[c], errors="coerce").replace([np.inf, -np.inf], np.nan)
        num_cols.append(c)

    if cleaned_n > 0 and not num_cols:
        exceptions.append(
            {"stage": "stats_infer", "code": "NO_ANALYZABLE_NUMERIC_FEATURES", "severity": "error", "detail": "No valid non-constant numeric columns."}
        )

    all_canonical_groups: list[str] = []
    group_counts_map: dict[str, int] = {}
    if group_col and cleaned_n > 0:
        vc_g = df[group_col].dropna().astype(str).value_counts()
        all_canonical_groups = sorted([str(g) for g in vc_g.index.tolist()])
        for g_str in all_canonical_groups:
            cnt = int(vc_g[g_str])
            group_counts_map[g_str] = cnt
            gtok = safe_metric_token(g_str)
            reg.register(f"group.count.{gtok}", cnt, str(cnt), f"Group '{g_str}' count", "stats_infer", "rows", cnt)

    # 1. Descriptive statistics & Pooled Z-Score Standardized Group Profiles
    descriptives: dict[str, Any] = {}
    standardized_profiles: dict[str, Any] = {
        "convention": "z = (x - pooled_feature_valid_mean) / pooled_feature_valid_sd (ddof=1)",
        "group_column": group_col,
        "canonical_groups": all_canonical_groups,
        "features": {},
    }

    for c in num_cols:
        ctok = safe_metric_token(c)
        valid_m = df[c].notna()
        s = df.loc[valid_m, c]
        orig_c_ids = [int(x) for x in df.loc[valid_m, "_orig_row_index"].tolist()] if "_orig_row_index" in df.columns else list(range(len(s)))
        arr = s.to_numpy(dtype=float)
        n_v = int(len(arr))
        miss_v = int(cleaned_n - n_v)
        mean_v = float(np.mean(arr))
        sd_v = float(np.std(arr, ddof=1))
        se_v = sd_v / math.sqrt(n_v)
        t_crit = float(stats.t.ppf(0.975, n_v - 1))
        ci_low, ci_high = mean_v - t_crit * se_v, mean_v + t_crit * se_v
        q25, med_v, q75 = [float(x) for x in np.percentile(arr, [25, 50, 75])]
        iqr_v = q75 - q25
        skew_v = float(stats.skew(arr, bias=False)) if n_v >= 3 else 0.0
        shapiro_p = None
        if 3 <= n_v <= 5000:
            try:
                with warnings.catch_warnings(), np.errstate(divide="ignore", invalid="ignore"):
                    warnings.simplefilter("ignore", RuntimeWarning)
                    _, sp = stats.shapiro(arr)
                shapiro_p = float(sp) if math.isfinite(float(sp)) else None
            except Exception:
                pass

        u = unit_map.get(c, "")
        reg.register(f"desc.{ctok}.n", n_v, str(n_v), f"{c} valid N", "stats_infer", "rows", n_v)
        reg.register(f"desc.{ctok}.mean", mean_v, format_num(mean_v), f"{c} mean", "stats_infer", u, n_v)
        reg.register(f"desc.{ctok}.sd", sd_v, format_num(sd_v), f"{c} SD", "stats_infer", u, n_v)
        reg.register(f"desc.{ctok}.median", med_v, format_num(med_v), f"{c} median", "stats_infer", u, n_v)
        reg.register(f"desc.{ctok}.iqr", iqr_v, format_num(iqr_v), f"{c} IQR", "stats_infer", u, n_v)

        by_group: dict[str, Any] = {}
        z_by_group: dict[str, Any] = {}
        desc_g_counts: dict[str, int] = {}
        desc_singletons: list[str] = []
        desc_absent: list[str] = []

        if group_col:
            sub_gc_mask = valid_m & df[group_col].notna()
            sub_gc = df.loc[sub_gc_mask]
            zprof_orig_ids = [int(x) for x in sub_gc["_orig_row_index"].tolist()] if "_orig_row_index" in sub_gc.columns else list(range(len(sub_gc)))
            for g_str in all_canonical_groups:
                gs = sub_gc.loc[sub_gc[group_col].astype(str) == g_str, c].to_numpy(dtype=float)
                gn = int(len(gs))
                if gn == 0:
                    desc_absent.append(g_str)
                    continue
                desc_g_counts[g_str] = gn
                if gn == 1:
                    desc_singletons.append(g_str)
                gm = float(np.mean(gs))
                gsd = float(np.std(gs, ddof=1)) if gn >= 2 else None
                gmed = float(np.median(gs))
                gq25, gq75 = [float(x) for x in np.percentile(gs, [25, 75])]
                gtok = safe_metric_token(g_str)
                reg.register(f"desc.{ctok}.group.{gtok}.n", gn, str(gn), f"{c} [{g_str}] N", "stats_infer", "rows", gn)
                reg.register(f"desc.{ctok}.group.{gtok}.mean", gm, format_num(gm), f"{c} [{g_str}] mean", "stats_infer", u, gn)
                if gsd is not None:
                    reg.register(f"desc.{ctok}.group.{gtok}.sd", gsd, format_num(gsd), f"{c} [{g_str}] SD", "stats_infer", u, gn)
                reg.register(f"desc.{ctok}.group.{gtok}.median", gmed, format_num(gmed), f"{c} [{g_str}] median", "stats_infer", u, gn)

                gz = (gs - mean_v) / sd_v
                zm = float(np.mean(gz))
                if gn >= 2:
                    zsd = float(np.std(gz, ddof=1))
                    zse = zsd / math.sqrt(gn)
                    zt = float(stats.t.ppf(0.975, gn - 1))
                    z_lo: float | None = float(zm - zt * zse)
                    z_hi: float | None = float(zm + zt * zse)
                else:
                    zsd, z_lo, z_hi = None, None, None
                reg.register(f"zprof.{ctok}.group.{gtok}.z_mean", zm, format_num(zm, 3), f"{c} [{g_str}] pooled Z-mean", "stats_infer", "SD", gn)
                if z_lo is not None and z_hi is not None:
                    reg.register(f"zprof.{ctok}.group.{gtok}.z_ci95_low", z_lo, format_num(z_lo, 3), f"{c} [{g_str}] Z 95% CI low", "stats_infer", "SD", gn)
                    reg.register(f"zprof.{ctok}.group.{gtok}.z_ci95_high", z_hi, format_num(z_hi, 3), f"{c} [{g_str}] Z 95% CI high", "stats_infer", "SD", gn)

                by_group[g_str] = {"n": gn, "mean": gm, "sd": gsd, "median": gmed, "iqr": float(gq75 - gq25)}
                z_by_group[g_str] = {"n": gn, "singleton": gn == 1, "z_mean": zm, "z_sd": zsd, "z_ci95_low": z_lo, "z_ci95_high": z_hi}

            pooled_z_n = int(sum(desc_g_counts.values()))
            reg.register(f"zprof.{ctok}.pooled_n", pooled_z_n, str(pooled_z_n), f"{c} grouped valid N", "stats_infer", "rows", pooled_z_n)
            cohort_descriptors[f"zprof.{ctok}"] = {
                "cohort_id": f"zprof.{ctok}",
                "cohort_metric_id": f"zprof.{ctok}.pooled_n",
                "feature": c,
                "n": pooled_z_n,
                "group_counts": desc_g_counts,
                "singleton_groups": desc_singletons,
                "absent_groups": desc_absent,
                "row_digest": row_locator_digest(zprof_orig_ids),
            }
            standardized_profiles["features"][c] = {
                "unit": u or "unspecified",
                "pooled_n": pooled_z_n,
                "pooled_mean": mean_v,
                "pooled_sd": sd_v,
                "absent_groups": desc_absent,
                "singleton_groups": desc_singletons,
                "groups": z_by_group,
            }

        cohort_descriptors[f"desc.{ctok}"] = {
            "cohort_id": f"desc.{ctok}",
            "cohort_metric_id": f"desc.{ctok}.n",
            "feature": c,
            "n": n_v,
            "group_counts": desc_g_counts,
            "singleton_groups": desc_singletons,
            "absent_groups": desc_absent,
            "row_digest": row_locator_digest(orig_c_ids),
        }

        descriptives[c] = {
            "metric_token": ctok,
            "n": n_v,
            "missing_n": miss_v,
            "unit": u,
            "mean": mean_v,
            "sd": sd_v,
            "se": se_v,
            "ci95_low": ci_low,
            "ci95_high": ci_high,
            "median": med_v,
            "q25": q25,
            "q75": q75,
            "iqr": iqr_v,
            "min": float(np.min(arr)),
            "max": float(np.max(arr)),
            "skewness": skew_v,
            "shapiro_p": shapiro_p,
            "by_group": by_group,
        }

    # 2. Assumption-checked group comparisons + raw-unit contrasts + post-hoc families
    group_comparisons: list[dict[str, Any]] = []
    req_posthoc = str(plan.get("posthoc_method", "auto"))
    if group_col and cleaned_n >= 4:
        raw_p_list: list[float] = []
        for c in num_cols:
            ctok = safe_metric_token(c)
            sub_mask = df[group_col].notna() & df[c].notna()
            sub = df.loc[sub_mask]
            grouped_arrays: list[tuple[str, np.ndarray]] = []
            included_g_counts: dict[str, int] = {}
            excluded_singleton_groups: list[str] = []
            absent_groups: list[str] = []
            infer_orig_ids: list[int] = []

            for g_str in all_canonical_groups:
                gdf = sub.loc[sub[group_col].astype(str) == g_str]
                arr = gdf[c].to_numpy(dtype=float)
                if len(arr) >= 2:
                    grouped_arrays.append((g_str, arr))
                    included_g_counts[g_str] = int(len(arr))
                    if "_orig_row_index" in gdf.columns:
                        infer_orig_ids.extend(int(x) for x in gdf["_orig_row_index"].tolist())
                elif len(arr) == 1:
                    excluded_singleton_groups.append(g_str)
                else:
                    absent_groups.append(g_str)

            k = len(grouped_arrays)
            if k < 2:
                skipped_columns.append({"column": c, "reason": "fewer_than_2_groups_with_n_ge_2"})
                continue

            arrays_only = [a for _, a in grouped_arrays]
            if float(np.ptp(np.concatenate(arrays_only))) <= 1e-15:
                skipped_columns.append({"column": c, "reason": "zero_variance_across_tested_groups"})
                continue

            included_groups = [g for g, _ in grouped_arrays]
            total_valid_n = int(sum(len(a) for a in arrays_only))
            min_group_n = int(min(len(a) for a in arrays_only))

            group_shapiro: dict[str, float | None] = {}
            all_normal = min_group_n >= 8
            for gname, garr in grouped_arrays:
                if 3 <= len(garr) <= 5000 and float(np.std(garr, ddof=1)) > 1e-15:
                    try:
                        with warnings.catch_warnings(), np.errstate(divide="ignore", invalid="ignore"):
                            warnings.simplefilter("ignore", RuntimeWarning)
                            _, sp = stats.shapiro(garr)
                        sp_f = float(sp)
                        group_shapiro[gname] = sp_f if math.isfinite(sp_f) else None
                        if not math.isfinite(sp_f) or sp_f < 0.05:
                            all_normal = False
                    except Exception:
                        group_shapiro[gname] = None
                        all_normal = False
                else:
                    group_shapiro[gname] = None
                    all_normal = False

            levene_p = None
            equal_var = False
            try:
                with warnings.catch_warnings(), np.errstate(divide="ignore", invalid="ignore"):
                    warnings.simplefilter("ignore", RuntimeWarning)
                    _, lp = stats.levene(*arrays_only, center="median")
                if math.isfinite(float(lp)):
                    levene_p = float(lp)
                    equal_var = levene_p >= 0.05
            except Exception:
                pass

            if k == 2:
                _, x1 = grouped_arrays[0]
                _, x2 = grouped_arrays[1]
                g_eff = hedges_g(x1, x2)
                if all_normal and equal_var:
                    t_stud, p_stud = stats.ttest_ind(x1, x2, equal_var=True)
                    chosen_test = "Student two-sample t-test"
                    stat_name, stat_val, p_val = "t", float(t_stud), float(p_stud)
                    eff_name, eff_val = "Hedges_g", g_eff
                    estimand = "difference_in_population_means"
                    rationale = f"All groups passed Shapiro-Wilk (p>=0.05, min_n={min_group_n}) and Levene homogeneity (p={format_pval(levene_p)})."
                elif all_normal and not equal_var:
                    t_welch, p_welch = stats.ttest_ind(x1, x2, equal_var=False)
                    chosen_test = "Welch unequal-variance t-test"
                    stat_name, stat_val, p_val = "t_Welch", float(t_welch), float(p_welch)
                    eff_name, eff_val = "Hedges_g", g_eff
                    estimand = "difference_in_population_means_heteroskedastic"
                    rationale = f"Groups passed Shapiro-Wilk normality but violated Levene homogeneity (p={format_pval(levene_p)})."
                else:
                    u_stat, p_mwu = stats.mannwhitneyu(x1, x2, alternative="two-sided")
                    # Signed rank-biserial r (+ means group 1 > group 2)
                    pdiffs_2 = (x1[:, None] - x2[None, :]).ravel() if len(x1) * len(x2) <= 250_000 else None
                    u_gt = float(np.sum(pdiffs_2 > 0) + 0.5 * np.sum(pdiffs_2 == 0)) if pdiffs_2 is not None else float(u_stat)
                    r_rb_signed = float(2.0 * (u_gt / (len(x1) * len(x2))) - 1.0)
                    chosen_test = "Mann-Whitney U test"
                    stat_name, stat_val, p_val = "U", float(u_stat), float(p_mwu)
                    eff_name, eff_val = "signed_rank_biserial_r", r_rb_signed
                    estimand = "stochastic_distributional_dominance (median shift only under equal-shape assumption)"
                    rationale = f"Non-normality or small group size detected (Shapiro p<0.05 or min_n={min_group_n}<8); selected non-parametric rank test."
            else:
                grand_mean = float(np.mean(np.concatenate(arrays_only)))
                ss_between = float(sum(len(a) * ((float(np.mean(a)) - grand_mean) ** 2) for a in arrays_only))
                ss_total = float(sum(np.sum((a - grand_mean) ** 2) for a in arrays_only))
                eta2 = ss_between / ss_total if ss_total > 0 else 0.0
                welch_res = welch_oneway_anova(arrays_only) if (all_normal and not equal_var) else None

                if all_normal and equal_var:
                    f_ols, p_ols = stats.f_oneway(*arrays_only)
                    chosen_test = "One-way ANOVA"
                    stat_name, stat_val, p_val = "F", float(f_ols), float(p_ols)
                    eff_name, eff_val = "eta_squared", float(eta2)
                    estimand = "omnibus_equality_of_group_means_homoskedastic"
                    rationale = f"k={k} groups satisfied Shapiro-Wilk normality and Levene homogeneity (p={format_pval(levene_p)})."
                elif all_normal and not equal_var and welch_res is not None:
                    chosen_test = "Welch heteroskedastic One-way ANOVA"
                    stat_name, stat_val, p_val = "F_Welch", float(welch_res[0]), float(welch_res[1])
                    eff_name, eff_val = "eta_squared", float(eta2)
                    estimand = "omnibus_equality_of_group_means_heteroskedastic"
                    rationale = f"k={k} groups normal per group, but Levene test indicated heterogeneous variances (p={format_pval(levene_p)})."
                else:
                    kw_h, p_kw = stats.kruskal(*arrays_only)
                    eps2_kw = float(kw_h) / ((total_valid_n * total_valid_n - 1.0) / (total_valid_n + 1.0)) if total_valid_n > k else 0.0
                    chosen_test = "Kruskal-Wallis H-test"
                    stat_name, stat_val, p_val = "H", float(kw_h), float(p_kw)
                    eff_name, eff_val = "epsilon_squared", float(min(1.0, max(0.0, eps2_kw)))
                    estimand = "omnibus_stochastic_distributional_equality (location shift requires similar group shapes)"
                    rationale = f"k={k} groups violated group normality or min_n={min_group_n}<8 (Levene p={format_pval(levene_p)}); selected non-parametric Kruskal-Wallis."

            if not math.isfinite(p_val):
                skipped_columns.append({"column": c, "reason": "non_finite_test_pvalue"})
                continue

            pairwise, pw_family = _compute_pairwise_contrasts(
                grouped_arrays, chosen_test, equal_var, requested_posthoc=req_posthoc, unit=unit_map.get(c, "")
            )

            cohort_descriptors[f"infer.{ctok}"] = {
                "cohort_id": f"infer.{ctok}",
                "cohort_metric_id": f"infer.{ctok}.valid_n",
                "feature": c,
                "n": total_valid_n,
                "group_counts": included_g_counts,
                "excluded_singleton_groups": excluded_singleton_groups,
                "absent_groups": absent_groups,
                "row_digest": row_locator_digest(infer_orig_ids),
            }

            raw_p_list.append(p_val)
            group_comparisons.append(
                {
                    "feature": c,
                    "metric_token": ctok,
                    "cohort_id": f"infer.{ctok}",
                    "unit": unit_map.get(c, ""),
                    "group_column": group_col,
                    "k_groups": k,
                    "included_groups": included_groups,
                    "included_group_counts": included_g_counts,
                    "excluded_singleton_groups": excluded_singleton_groups,
                    "absent_groups": absent_groups,
                    "valid_n": total_valid_n,
                    "group_shapiro_p": group_shapiro,
                    "levene_p": levene_p,
                    "selected_test": chosen_test,
                    "estimand": estimand,
                    "selection_rationale": rationale,
                    "stat_name": stat_name,
                    "statistic": stat_val,
                    "raw_p": p_val,
                    "omnibus_multiplicity_family": f"all_{len(num_cols)}_eligible_features",
                    "pairwise_multiplicity_family": pw_family,
                    "effect_size_name": eff_name,
                    "effect_size": eff_val,
                    "pairwise_posthoc": pairwise,
                }
            )

        bh_adj = adjust_pvalues_bh(raw_p_list)
        holm_adj = adjust_pvalues_holm(raw_p_list)
        for comp, p_bh, p_hm in zip(group_comparisons, bh_adj, holm_adj):
            comp["adj_p_bh"] = p_bh
            comp["adj_p_holm"] = p_hm
            ftok = comp["metric_token"]
            fc = comp["feature"]
            u_c = comp["unit"]
            reg.register(f"infer.{ftok}.valid_n", comp["valid_n"], str(comp["valid_n"]), f"{fc} group test N", "stats_infer", "rows", comp["valid_n"])
            reg.register(f"infer.{ftok}.stat", comp["statistic"], format_num(comp["statistic"]), f"{fc} {comp['stat_name']}", "stats_infer")
            reg.register(f"infer.{ftok}.raw_p", comp["raw_p"], format_pval(comp["raw_p"]), f"{fc} raw p-value", "stats_infer")
            reg.register(f"infer.{ftok}.adj_p_bh", p_bh, format_pval(p_bh), f"{fc} BH-FDR adjusted p-value", "stats_infer")
            reg.register(f"infer.{ftok}.adj_p_holm", p_hm, format_pval(p_hm), f"{fc} Holm adjusted p-value", "stats_infer")
            reg.register(f"infer.{ftok}.effect_size", comp["effect_size"], format_num(comp["effect_size"]), f"{fc} {comp['effect_size_name']}", "stats_infer")
            for pw in comp["pairwise_posthoc"]:
                ga_tok = safe_metric_token(pw["group_a"])
                gb_tok = safe_metric_token(pw["group_b"])
                pwtok = f"{ga_tok}__vs__{gb_tok}"
                reg.register(f"pw.{ftok}.{pwtok}.mean_diff", pw["mean_diff"], format_num(pw["mean_diff"]), f"{fc} ({pw['pair']}) mean diff", "stats_infer", u_c)
                reg.register(f"pw.{ftok}.{pwtok}.hedges_g", pw["hedges_g"], format_num(pw["hedges_g"], 3), f"{fc} ({pw['pair']}) Hedges g", "stats_infer")
                reg.register(f"pw.{ftok}.{pwtok}.rank_biserial_r", pw["signed_rank_biserial_r"], format_num(pw["signed_rank_biserial_r"], 3), f"{fc} ({pw['pair']}) signed r_rb", "stats_infer")
                reg.register(f"pw.{ftok}.{pwtok}.adj_p", pw["primary_adj_p"], format_pval(pw["primary_adj_p"]), f"{fc} ({pw['pair']}) post-hoc p", "stats_infer")

        group_comparisons.sort(key=lambda x: (x["adj_p_bh"], -abs(x["effect_size"])))

    # 3. Uncapped / Budget-Disclosed Bivariate Correlations + Seeded Spearman Bootstrap CIs + Within-Group Analysis
    correlations: list[dict[str, Any]] = []
    within_group_correlations: dict[str, Any] | None = None
    req_corr_method = str(plan.get("correlation_method", "auto")).strip().lower()
    max_corr_feats = int(plan.get("max_correlation_features", 60))

    if len(num_cols) >= 2 and cleaned_n >= 4:
        pairs_to_test: list[tuple[str, str]] = []
        full_matrix_requested = bool(plan.get("full_correlation_matrix", False))
        if target_col and target_col in num_cols and not full_matrix_requested:
            for c in num_cols:
                if c != target_col:
                    pairs_to_test.append((c, target_col))
        else:
            if len(num_cols) > max_corr_feats:
                exceptions.append(
                    {
                        "stage": "stats_infer",
                        "code": "CORRELATION_MATRIX_BUDGET_CAPPED",
                        "severity": "info",
                        "detail": f"Capped pairwise correlation matrix at first {max_corr_feats} of {len(num_cols)} features (override via max_correlation_features in analysis_plan.json).",
                    }
                )
            cap_m = min(max_corr_feats, len(num_cols))
            for i in range(cap_m):
                for j in range(i + 1, cap_m):
                    pairs_to_test.append((num_cols[i], num_cols[j]))

        cluster_arr_full = df[cluster_cols[0]].to_numpy() if cluster_cols else None
        corr_raw_ps: list[float] = []
        do_boot = len(pairs_to_test) <= 120  # fast seeded bootstrap for all Wine (78), Iris (6), Concrete (8) pairs!

        for idx_pair, (cx, cy) in enumerate(pairs_to_test):
            pmask = df[cx].notna() & df[cy].notna()
            sub = df.loc[pmask, [cx, cy]]
            if len(sub) < 4:
                continue
            vx = sub[cx].to_numpy(dtype=float)
            vy = sub[cy].to_numpy(dtype=float)
            if float(np.std(vx, ddof=1)) <= 1e-15 or float(np.std(vy, ddof=1)) <= 1e-15:
                continue
            pr, pp = stats.pearsonr(vx, vy)
            sr, sp = stats.spearmanr(vx, vy)
            nx_sh = descriptives.get(cx, {}).get("shapiro_p")
            ny_sh = descriptives.get(cy, {}).get("shapiro_p")
            both_norm = (nx_sh is not None and nx_sh >= 0.05) and (ny_sh is not None and ny_sh >= 0.05)

            if req_corr_method == "pearson":
                prim_method, prim_r, prim_p = "Pearson_r", float(pr), float(pp)
            elif req_corr_method == "spearman":
                prim_method, prim_r, prim_p = "Spearman_rho", float(sr), float(sp)
            else:
                prim_method = "Pearson_r" if both_norm else "Spearman_rho"
                prim_r = float(pr) if both_norm else float(sr)
                prim_p = float(pp) if both_norm else float(sp)

            if not math.isfinite(prim_p):
                continue

            pair_n = int(len(sub))
            pair_orig_ids = [int(x) for x in df.loc[pmask, "_orig_row_index"].tolist()] if "_orig_row_index" in df.columns else list(range(pair_n))
            p_ci_lo, p_ci_hi = fisher_z_ci(float(pr), pair_n)
            if do_boot:
                cl_sub = cluster_arr_full[pmask.to_numpy()] if cluster_arr_full is not None else None
                s_ci_lo, s_ci_hi, s_ci_method = spearman_bootstrap_ci(vx, vy, cluster_ids=cl_sub, n_boot=250, seed=20260404 + idx_pair)
            else:
                s_ci_lo, s_ci_hi, s_ci_method = None, None, "unavailable_matrix_budget_gt_120_pairs"

            ptok = f"{safe_metric_token(cx)}__vs__{safe_metric_token(cy)}"
            cohort_descriptors[f"corr.{ptok}"] = {
                "cohort_id": f"corr.{ptok}",
                "cohort_metric_id": f"corr.{ptok}.n",
                "var_x": cx,
                "var_y": cy,
                "n": pair_n,
                "row_digest": row_locator_digest(pair_orig_ids),
            }

            corr_raw_ps.append(prim_p)
            correlations.append(
                {
                    "var_x": cx,
                    "var_y": cy,
                    "pair_token": ptok,
                    "cohort_id": f"corr.{ptok}",
                    "association_type": "pooled_unadjusted_marginal_bivariate",
                    "requested_family": req_corr_method,
                    "n": pair_n,
                    "primary_method": prim_method,
                    "primary_r": prim_r,
                    "primary_p": prim_p,
                    "primary_ci95": [p_ci_lo, p_ci_hi] if prim_method == "Pearson_r" else [s_ci_lo, s_ci_hi],
                    "pearson_r": float(pr),
                    "pearson_p": float(pp),
                    "pearson_ci95": [p_ci_lo, p_ci_hi],
                    "spearman_rho": float(sr),
                    "spearman_p": float(sp),
                    "spearman_ci95": [s_ci_lo, s_ci_hi],
                    "spearman_ci_method": s_ci_method,
                }
            )

        bh_c = adjust_pvalues_bh(corr_raw_ps)
        holm_c = adjust_pvalues_holm(corr_raw_ps)
        for c_entry, c_adj_bh, c_adj_hm in zip(correlations, bh_c, holm_c):
            c_entry["adj_p_bh"] = c_adj_bh
            c_entry["adj_p_holm"] = c_adj_hm
            ptok = c_entry["pair_token"]
            reg.register(f"corr.{ptok}.n", c_entry["n"], str(c_entry["n"]), f"Pairwise N {c_entry['var_x']} vs {c_entry['var_y']}", "stats_infer", "rows", c_entry["n"])
            reg.register(f"corr.{ptok}.r", c_entry["primary_r"], format_num(c_entry["primary_r"]), f"Correlation {c_entry['var_x']} vs {c_entry['var_y']}", "stats_infer", "", c_entry["n"])
            reg.register(f"corr.{ptok}.pearson_r", c_entry["pearson_r"], format_num(c_entry["pearson_r"]), f"Pearson r {c_entry['var_x']} vs {c_entry['var_y']}", "stats_infer", "", c_entry["n"])
            reg.register(f"corr.{ptok}.spearman_rho", c_entry["spearman_rho"], format_num(c_entry["spearman_rho"]), f"Spearman rho {c_entry['var_x']} vs {c_entry['var_y']}", "stats_infer", "", c_entry["n"])
            reg.register(f"corr.{ptok}.adj_p_bh", c_adj_bh, format_pval(c_adj_bh), f"Correlation {c_entry['var_x']} vs {c_entry['var_y']} BH-p", "stats_infer", "", c_entry["n"])
            reg.register(f"corr.{ptok}.adj_p_holm", c_adj_hm, format_pval(c_adj_hm), f"Correlation {c_entry['var_x']} vs {c_entry['var_y']} Holm-p", "stats_infer", "", c_entry["n"])
        correlations.sort(key=lambda x: (x["adj_p_bh"], -abs(x["primary_r"])))

        # Pooled vs Within-Group Correlation Decomposition (catches Simpson's paradox on Iris/Wine!)
        if group_col and correlations and len(all_canonical_groups) >= 2:
            wg_pairs: list[dict[str, Any]] = []
            reversals: list[dict[str, Any]] = []
            for cr in correlations[:78]:
                cx, cy = cr["var_x"], cr["var_y"]
                pooled_r = cr["pearson_r"]
                per_g: dict[str, Any] = {}
                g_signs: list[int] = []
                for g_str in all_canonical_groups:
                    gsub = df.loc[df[group_col].astype(str) == g_str, [cx, cy]].dropna()
                    if len(gsub) >= 6:
                        gx = gsub[cx].to_numpy(dtype=float)
                        gy = gsub[cy].to_numpy(dtype=float)
                        if float(np.std(gx, ddof=1)) > 1e-15 and float(np.std(gy, ddof=1)) > 1e-15:
                            gpr, gpp = stats.pearsonr(gx, gy)
                            gsr, gsp = stats.spearmanr(gx, gy)
                            per_g[g_str] = {"n": int(len(gsub)), "pearson_r": float(gpr), "pearson_p": float(gpp), "spearman_rho": float(gsr), "spearman_p": float(gsp)}
                            if abs(float(gpr)) >= 0.15:
                                g_signs.append(1 if float(gpr) > 0 else -1)
                pooled_sign = 1 if pooled_r > 0.08 else (-1 if pooled_r < -0.08 else 0)
                is_reversal = bool(pooled_sign != 0 and len(g_signs) >= 2 and all(s == -pooled_sign for s in g_signs))
                entry_wg = {
                    "var_x": cx,
                    "var_y": cy,
                    "pooled_pearson_r": pooled_r,
                    "pooled_spearman_rho": cr["spearman_rho"],
                    "within_groups": per_g,
                    "simpson_sign_reversal": is_reversal,
                }
                wg_pairs.append(entry_wg)
                if is_reversal:
                    reversals.append(entry_wg)
            within_group_correlations = {
                "group_column": group_col,
                "pairs_evaluated": len(wg_pairs),
                "simpson_sign_reversals_count": len(reversals),
                "simpson_sign_reversals": reversals,
                "pairs": wg_pairs,
            }

    # 4. Multivariable OLS Regression & Cross-Sectional Age/Progression Strata
    ols_result: dict[str, Any] | None = None
    if target_col and target_col in num_cols and len(num_cols) >= 2:
        preds = [c for c in num_cols if c != target_col]
        ols_result = ols_regression_with_diagnostics(
            df,
            target_col,
            preds,
            id_cols=roles.get("id_columns", []),
            strata_age_col=strata_col,
            unit_map=unit_map,
            include_model_comparison=True,
        )
        if ols_result:
            cohort_descriptors["ols.primary"] = {
                "cohort_id": "ols.primary",
                "cohort_metric_id": "reg.n",
                "n": ols_result["n"],
                "row_digest": ols_result["fitted_row_digest"],
            }
            reg.register("reg.n", ols_result["n"], str(ols_result["n"]), "OLS complete-case N", "stats_infer", "rows", ols_result["n"])
            reg.register("reg.r2", ols_result["r2"], format_num(ols_result["r2"]), "OLS R-squared", "stats_infer")
            if ols_result.get("adj_r2") is not None:
                reg.register("reg.adj_r2", ols_result["adj_r2"], format_num(ols_result["adj_r2"]), "OLS Adjusted R-squared", "stats_infer")
            reg.register("reg.rmse", ols_result["in_sample_rmse"], format_num(ols_result["in_sample_rmse"]), "OLS In-Sample RMSE", "stats_infer", unit_map.get(target_col, ""))
            reg.register("reg.mae", ols_result["in_sample_mae"], format_num(ols_result["in_sample_mae"]), "OLS In-Sample MAE", "stats_infer", unit_map.get(target_col, ""))
            if ols_result.get("classical_f_stat") is not None:
                reg.register("reg.f_stat", ols_result["classical_f_stat"], format_num(ols_result["classical_f_stat"]), "OLS classical F-statistic", "stats_infer")
                reg.register("reg.f_pval", ols_result["classical_f_pval"], format_pval(ols_result["classical_f_pval"]), "OLS classical F p-value", "stats_infer")
            if ols_result.get("bp_heteroskedasticity_lm") is not None:
                reg.register("reg.bp_lm_stat", ols_result["bp_heteroskedasticity_lm"], format_num(ols_result["bp_heteroskedasticity_lm"]), "Koenker-BP heteroskedasticity LM", "stats_infer")
                reg.register("reg.bp_lm_pval", ols_result["bp_heteroskedasticity_p"], format_pval(ols_result["bp_heteroskedasticity_p"]), "Koenker-BP heteroskedasticity p-value", "stats_infer")
            if ols_result.get("residual_shapiro_w") is not None:
                reg.register("reg.resid_shapiro_w", ols_result["residual_shapiro_w"], format_num(ols_result["residual_shapiro_w"]), "OLS residual Shapiro-Wilk W", "stats_infer")
                reg.register("reg.resid_shapiro_p", ols_result["residual_shapiro_p"], format_pval(ols_result["residual_shapiro_p"]), "OLS residual Shapiro-Wilk p", "stats_infer")
            inf_d = ols_result.get("influence_diagnostics", {})
            if inf_d.get("max_cooks_distance") is not None:
                reg.register("reg.max_cooks_d", inf_d["max_cooks_distance"], format_num(inf_d["max_cooks_distance"]), "Maximum Cook's distance", "stats_infer")
                reg.register("reg.influential_cooks_n", inf_d["n_influential_cooks_gt_4_over_n"], str(inf_d["n_influential_cooks_gt_4_over_n"]), "Rows with Cook's D > 4/N", "stats_infer", "rows")
            mc_d = ols_result.get("model_comparison")
            if isinstance(mc_d, dict):
                for m_item in mc_d.get("models", []):
                    mtok = safe_metric_token(m_item["model_id"])
                    if m_item["held_out_cv_rmse"] is None:
                        continue
                    reg.register(f"cv.{mtok}.held_out_rmse", m_item["held_out_cv_rmse"], format_num(m_item["held_out_cv_rmse"]), f"{m_item['model_id']} grouped CV RMSE", "stats_infer", unit_map.get(target_col, ""))
                    reg.register(f"cv.{mtok}.held_out_mae", m_item["held_out_cv_mae"], format_num(m_item["held_out_cv_mae"]), f"{m_item['model_id']} grouped CV MAE", "stats_infer", unit_map.get(target_col, ""))
                    if m_item.get("in_sample_adj_r2") is not None:
                        reg.register(f"cv.{mtok}.in_sample_adj_r2", m_item["in_sample_adj_r2"], format_num(m_item["in_sample_adj_r2"]), f"{m_item['model_id']} in-sample Adj R2", "stats_infer")

            for cf in ols_result["coefficients"]:
                if cf["term"] == "(Intercept)":
                    continue
                ptok = cf["metric_token"]
                if cf.get("estimate") is not None:
                    reg.register(f"reg.coef.{ptok}.estimate", cf["estimate"], format_num(cf["estimate"]), f"OLS slope {cf['term']}", "stats_infer")
                if cf.get("se_primary") is not None:
                    reg.register(f"reg.coef.{ptok}.se_primary", cf["se_primary"], format_num(cf["se_primary"]), f"OLS primary SE {cf['term']}", "stats_infer")
                if cf.get("se_hc3") is not None:
                    reg.register(f"reg.coef.{ptok}.se_hc3", cf["se_hc3"], format_num(cf["se_hc3"]), f"OLS HC3 SE {cf['term']}", "stats_infer")
                if cf.get("p_val") is not None:
                    reg.register(f"reg.coef.{ptok}.p_val", cf["p_val"], format_pval(cf["p_val"]), f"OLS p-value {cf['term']}", "stats_infer")
                if cf.get("std_beta") is not None:
                    reg.register(f"reg.coef.{ptok}.std_beta", cf["std_beta"], format_num(cf["std_beta"]), f"OLS Std. Beta {cf['term']}", "stats_infer")
                if cf.get("vif") is not None:
                    reg.register(f"reg.coef.{ptok}.vif", cf["vif"], format_num(cf["vif"], 2), f"OLS VIF {cf['term']}", "stats_infer")

    age_strata_summary: dict[str, Any] | None = None
    if strata_col and target_col and strata_col in num_cols and target_col in num_cols:
        age_strata_summary, strata_orig_ids = compute_cross_sectional_strata(df, strata_col, target_col)
        if age_strata_summary:
            cohort_descriptors["strata.primary"] = {
                "cohort_id": "strata.primary",
                "cohort_metric_id": "strata.total_n",
                "strata_column": strata_col,
                "target_column": target_col,
                "n": age_strata_summary["total_n"],
                "level_counts": {lv["stratum"]: lv["n"] for lv in age_strata_summary["levels"]},
                "row_digest": row_locator_digest(strata_orig_ids),
            }
            reg.register("strata.total_n", age_strata_summary["total_n"], str(age_strata_summary["total_n"]), f"{strata_col} x {target_col} valid N", "stats_infer", "rows", age_strata_summary["total_n"])
            if age_strata_summary.get("spearman_trend_rho") is not None:
                reg.register("strata.spearman_rho", age_strata_summary["spearman_trend_rho"], format_num(age_strata_summary["spearman_trend_rho"], 3), f"{strata_col} trend Spearman rho", "stats_infer")
            for lv in age_strata_summary["levels"]:
                ltok = safe_metric_token(lv["stratum"])
                reg.register(f"strata.{ltok}.n", lv["n"], str(lv["n"]), f"{strata_col}={lv['stratum']} N", "stats_infer", "rows", lv["n"])
                reg.register(f"strata.{ltok}.mean", lv["mean"], format_num(lv["mean"]), f"{strata_col}={lv['stratum']} mean {target_col}", "stats_infer", unit_map.get(target_col, ""), lv["n"])
                reg.register(f"strata.{ltok}.median", lv["median"], format_num(lv["median"]), f"{strata_col}={lv['stratum']} median {target_col}", "stats_infer", unit_map.get(target_col, ""), lv["n"])

    # 5. Strict Same-Group / Same-Method Sensitivity Checks (with BH-FDR Re-Evaluation & Exact Cohort Duplicate Recomputation)
    sensitivity: dict[str, Any] = {}
    rep_sig_cols = [c for c in dup_grain.get("signature_columns_used", []) if c in df.columns]

    if group_comparisons:
        for label_s, mask_col in (("without_feature_replicates", "_is_feature_duplicate"), ("without_iqr_outliers", "_has_iqr_outlier")):
            if mask_col not in df.columns and label_s != "without_feature_replicates":
                continue
            per_feat_sens: list[dict[str, Any]] = []
            comparable_indices: list[int] = []
            comparable_raw_ps: list[float] = []
            total_excluded_max = 0

            for gc in group_comparisons:
                tf = gc["feature"]
                sub_full = df[[group_col, tf]].dropna()
                if label_s == "without_feature_replicates":
                    # Recompute duplicate membership directly on the cohort used by this feature test!
                    dedup_cols = rep_sig_cols if (rep_sig_cols and all(c in df.columns for c in rep_sig_cols)) else [group_col, tf]
                    cohort_idx = sub_full.index
                    cohort_dup_mask = df.loc[cohort_idx].duplicated(subset=dedup_cols, keep="first")
                    exc_n = int(cohort_dup_mask.sum())
                    sub_keep = sub_full.loc[~cohort_dup_mask]
                else:
                    m_bool = df.loc[sub_full.index, mask_col].astype(bool)
                    exc_n = int(m_bool.sum())
                    sub_keep = sub_full.loc[~m_bool]
                total_excluded_max = max(total_excluded_max, exc_n)

                sub_grouped = {
                    str(gv): gdf[tf].to_numpy(dtype=float)
                    for gv, gdf in sub_keep.groupby(group_col)
                }
                ev = eval_exact_selected_group_test(gc["selected_test"], gc["included_groups"], sub_grouped)
                if ev["comparison_available"]:
                    comparable_indices.append(len(per_feat_sens))
                    comparable_raw_ps.append(ev["subset_raw_p"])
                    per_feat_sens.append(
                        {
                            "feature": tf,
                            "test_family": gc["selected_test"],
                            "comparison_available": True,
                            "unavailable_reason": None,
                            "excluded_in_cohort_n": exc_n,
                            "subset_n": ev["subset_n"],
                            "included_group_sizes": ev["included_group_sizes"],
                            "subset_statistic": ev["subset_statistic"],
                            "subset_raw_p": ev["subset_raw_p"],
                            "subset_effect_size": ev["subset_effect_size"],
                            "effect_size_delta": float(ev["subset_effect_size"] - gc["effect_size"]),
                            "raw_p_decision_unchanged_at_0_05": (ev["subset_raw_p"] < 0.05) == (gc["raw_p"] < 0.05),
                        }
                    )
                else:
                    per_feat_sens.append(
                        {
                            "feature": tf,
                            "test_family": gc["selected_test"],
                            "comparison_available": False,
                            "unavailable_reason": ev["unavailable_reason"],
                            "excluded_in_cohort_n": exc_n,
                        }
                    )

            if total_excluded_max > 0:
                sub_bh = adjust_pvalues_bh(comparable_raw_ps)
                orig_by_feat = {gc["feature"]: gc for gc in group_comparisons}
                for idx_c, bh_val in zip(comparable_indices, sub_bh):
                    item_s = per_feat_sens[idx_c]
                    orig_gc = orig_by_feat[item_s["feature"]]
                    item_s["subset_adj_p_bh"] = bh_val
                    item_s["bh_fdr_decision_unchanged_at_0_05"] = (bh_val < 0.05) == (orig_gc["adj_p_bh"] < 0.05)

                comp_only = [x for x in per_feat_sens if x["comparison_available"]]
                sensitivity[label_s] = {
                    "max_excluded_rows_in_tested_cohorts": total_excluded_max,
                    "features_total": len(per_feat_sens),
                    "features_comparable": len(comp_only),
                    "features_unavailable": len(per_feat_sens) - len(comp_only),
                    "all_bh_fdr_decisions_unchanged": all(x.get("bh_fdr_decision_unchanged_at_0_05", False) for x in comp_only) if comp_only else None,
                    "all_raw_p_decisions_unchanged": all(x.get("raw_p_decision_unchanged_at_0_05", False) for x in comp_only) if comp_only else None,
                    "per_feature": per_feat_sens,
                }

    elif ols_result:
        orig_r2 = ols_result.get("adj_r2")
        orig_coefs = {c["term"]: c for c in ols_result["coefficients"] if c["term"] != "(Intercept)" and c.get("identifiable")}
        fit_cols = [ols_result["target"]] + ols_result["predictors"]
        fit_complete_df = df.loc[df[fit_cols].apply(pd.to_numeric, errors="coerce").replace([np.inf, -np.inf], np.nan).notna().all(axis=1)]

        for label_s in ("without_exact_cohort_replicates", "without_iqr_outliers"):
            if label_s == "without_exact_cohort_replicates":
                sig_c = rep_sig_cols if (rep_sig_cols and all(c in fit_complete_df.columns for c in rep_sig_cols)) else fit_cols
                c_dup_m = fit_complete_df.duplicated(subset=sig_c, keep="first")
                exc_n = int(c_dup_m.sum())
                sub_df = fit_complete_df.loc[~c_dup_m]
            else:
                if "_has_iqr_outlier" not in fit_complete_df.columns:
                    continue
                o_m = fit_complete_df["_has_iqr_outlier"].astype(bool)
                exc_n = int(o_m.sum())
                sub_df = fit_complete_df.loc[~o_m]

            if exc_n <= 0:
                continue

            sub_ols = ols_regression_with_diagnostics(
                sub_df,
                ols_result["target"],
                ols_result["predictors"],
                id_cols=roles.get("id_columns", []),
                strata_age_col=strata_col,
                unit_map=unit_map,
                include_model_comparison=False,
            )
            if sub_ols:
                coef_deltas: list[dict[str, Any]] = []
                for scf in sub_ols["coefficients"]:
                    tname = scf["term"]
                    if tname in orig_coefs and scf.get("identifiable") and scf.get("estimate") is not None:
                        ocf = orig_coefs[tname]
                        o_est, s_est = float(ocf["estimate"]), float(scf["estimate"])
                        sign_same = (o_est >= 0) == (s_est >= 0) or (abs(o_est) < 1e-12 and abs(s_est) < 1e-12)
                        sig_same = (
                            (scf["p_val"] < 0.05) == (ocf["p_val"] < 0.05)
                            if (scf.get("p_val") is not None and ocf.get("p_val") is not None)
                            else None
                        )
                        ci_overlap = (
                            max(float(ocf["ci95_low"]), float(scf["ci95_low"])) <= min(float(ocf["ci95_high"]), float(scf["ci95_high"]))
                            if (ocf.get("ci95_low") is not None and scf.get("ci95_low") is not None)
                            else None
                        )
                        coef_deltas.append(
                            {
                                "term": tname,
                                "orig_estimate": o_est,
                                "subset_estimate": s_est,
                                "estimate_delta": float(s_est - o_est),
                                "orig_ci95": [ocf.get("ci95_low"), ocf.get("ci95_high")],
                                "subset_ci95": [scf.get("ci95_low"), scf.get("ci95_high")],
                                "sign_unchanged": sign_same,
                                "significance_unchanged_at_0_05": sig_same,
                                "ci95_overlaps_reference": ci_overlap,
                            }
                        )
                all_signs = all(x["sign_unchanged"] for x in coef_deltas) if coef_deltas else False
                all_sigs = all(x["significance_unchanged_at_0_05"] is True for x in coef_deltas if x["significance_unchanged_at_0_05"] is not None)
                sensitivity[label_s] = {
                    "target": ols_result["target"],
                    "excluded_rows_in_ols_cohort_n": exc_n,
                    "subset_n": sub_ols["n"],
                    "r2": sub_ols["r2"],
                    "adj_r2": sub_ols["adj_r2"],
                    "adj_r2_delta": (float(sub_ols["adj_r2"] - orig_r2) if (sub_ols.get("adj_r2") is not None and orig_r2 is not None) else None),
                    "in_sample_rmse": sub_ols["in_sample_rmse"],
                    "rmse_delta": float(sub_ols["in_sample_rmse"] - ols_result["in_sample_rmse"]),
                    "all_predictor_signs_unchanged": all_signs,
                    "all_predictor_significance_unchanged": all_sigs,
                    "all_predictor_signs_and_sig_stable": bool(all_signs and all_sigs),
                    "per_predictor": coef_deltas,
                }

        if ols_result.get("composition_cluster_robust_inference"):
            cl_inf = ols_result["composition_cluster_robust_inference"]
            cl_comp: list[dict[str, Any]] = []
            for ct in cl_inf["terms"]:
                ocf = orig_coefs.get(ct["term"])
                if ocf and ocf.get("p_val") is not None and ct.get("p_val_cluster") is not None:
                    cl_comp.append(
                        {
                            "term": ct["term"],
                            "se_hc3_or_primary": ocf["se_primary"],
                            "se_cr1_cluster": ct["se_cr1_cluster"],
                            "se_inflation_ratio": float(ct["se_cr1_cluster"] / ocf["se_primary"]) if ocf["se_primary"] > 1e-18 else None,
                            "hc3_p_val": ocf["p_val"],
                            "cluster_p_val": ct["p_val_cluster"],
                            "significance_preserved_under_clustering": (ct["p_val_cluster"] < 0.05) == (ocf["p_val"] < 0.05),
                        }
                    )
            sensitivity["composition_cluster_dependence_sensitivity"] = {
                "n_composition_clusters": cl_inf["n_composition_clusters"],
                "cluster_definition": cl_inf["cluster_definition"],
                "all_significance_preserved_under_clustering": all(x["significance_preserved_under_clustering"] for x in cl_comp) if cl_comp else None,
                "per_predictor": cl_comp,
            }

    stats_doc = {
        "stage": "stats_infer",
        "timestamp": utc_now_iso(),
        "analyzed_row_count": cleaned_n,
        "roles": {
            "task_type": forced_task_type or ("grouped" if group_col else ("regression" if ols_result else "descriptive")),
            "id_columns": roles.get("id_columns", []),
            "cluster_columns": cluster_cols,
            "excluded_fk_columns": roles.get("excluded_fk_columns", []),
            "group_column": group_col,
            "target_column": target_col,
            "strata_column": strata_col,
            "numeric_features": num_cols,
            "stage2_eligible_columns": stage2_eligible_cols,
        },
        "cohort_descriptors": cohort_descriptors,
        "group_counts": group_counts_map,
        "descriptives": descriptives,
        "standardized_profiles": standardized_profiles if group_col else None,
        "group_comparisons": group_comparisons,
        "correlations": correlations,
        "within_group_correlations": within_group_correlations,
        "ols_regression": ols_result,
        "age_strata_summary": age_strata_summary,
        "sensitivity_checks": sensitivity,
        "skipped_columns": skipped_columns,
        "exceptions": exceptions,
    }
    stats_path = s3_dir / "stage3_stats_results.json"
    cm_path = s3_dir / "canonical_metrics.json"
    atomic_write_json(stats_path, sanitize_json_value(stats_doc))
    atomic_write_json(cm_path, reg.to_dict())

    return {
        "artifacts": [stats_path, cm_path],
        "summary": {
            "analyzed_row_count": cleaned_n,
            "numeric_features_tested": len(num_cols),
            "group_comparisons_count": len(group_comparisons),
            "correlations_count": len(correlations),
            "ols_fitted": ols_result is not None,
            "model_comparison_fitted": bool(ols_result and ols_result.get("model_comparison")),
            "age_strata_levels": age_strata_summary["k_levels"] if age_strata_summary else 0,
            "cohorts_registered": len(cohort_descriptors),
            "canonical_metrics_registered": len(reg.metrics),
        },
    }
