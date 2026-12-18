#!/usr/bin/env python3
"""Stage 4 Publication Visualization Engine with Per-Facet Cohort Verification (v5.0).

Implements Codex v3 P0 #3 & P1 #4 figure upgrades:
1. Per-facet cohort binding: every subplot/facet consumes its exact Stage 3 cohort selection and
   writes `facets` (`cohort_id`, `cohort_metric_id`, `plotted_n`, `group_counts`, `absent_groups`,
   `singleton_groups`, `plotted_row_digest`) into `plot_manifest.json`.
2. Grouped Figure 1: unconnected horizontal Z-score intervals (`fmt="o"`, never connecting unrelated
   features), absent groups rendered as true gaps, singletons (`n=1`) rendered as open circles without
   error bars; Panel B plots `-log10(BH-FDR p)` on a single valid statistical axis in BH-adjusted `p`
   order with a dedicated right annotation column for typed effect estimates (`eta²`, `eps²`, `g`, `r_rb`).
3. Grouped Figure 2: readable 3-column raw-unit small-multiples grid (paginated cleanly if >15 features
   with full feature index), stable `group_color_map` across all facets, wrapped collision-free labels,
   units & per-feature `n=...` in titles, and one shared figure-level mark legend.
4. Regression Figure 1: shared-limit equal-aspect Observed-vs-Fitted (`In-sample RMSE`), standardized
   beta forest (marking aliased terms), Residuals-vs-Fitted highlighting `Cook's D > 4/N` with 1-based
   row locators, and Normal Q-Q of internally studentized residuals.
5. Regression Figure 2: signed marginal correlation dot-and-95%-CI intervals with pairwise `n`, plus
   log-spaced numeric curing-age axis (`strata.primary`, verifying `strata.total_n` independently of
   `reg.n`!) or true pairwise-cohort marginal scatter fallback.
6. Quality Figure 3: row-accounting waterfall + Stage 2 full-field completeness/outlier profile
   (including `all_null` and `zero_variance` skipped-field disclosures).
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import textwrap
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.font_manager as fm
import matplotlib.lines as mlines
import matplotlib.patches as mpatches
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy import stats

from contract_guard import atomic_write_json, sanitize_json_value, utc_now_iso
from stats_engine import (
    clean_group_label_str,
    format_num,
    format_pval,
    read_cleaned_analytical_table,
    row_locator_digest,
    safe_metric_token,
)

OKABE_ITO = [
    "#0072B2",  # Blue
    "#D55E00",  # Vermilion
    "#009E73",  # Bluish green
    "#CC79A7",  # Reddish purple
    "#E69F00",  # Orange
    "#56B4E9",  # Sky blue
    "#333333",  # Charcoal
]


def configure_matplotlib_fonts() -> bool:
    cjk_candidates = [
        "Noto Sans CJK SC",
        "Source Han Sans SC",
        "WenQuanYi Micro Hei",
        "Microsoft YaHei",
        "SimHei",
        "PingFang SC",
    ]
    installed = {f.name for f in fm.fontManager.ttflist}
    found_cjk = [c for c in cjk_candidates if c in installed]
    plt.rcParams["font.sans-serif"] = found_cjk + ["DejaVu Sans", "Arial", "Helvetica"]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["svg.fonttype"] = "none"
    plt.rcParams["pdf.fonttype"] = 42
    plt.rcParams["ps.fonttype"] = 42
    return len(found_cjk) > 0


def safe_plot_label(text: str, has_cjk_font: bool, fallback_prefix: str = "item") -> str:
    s = str(text).strip()
    if has_cjk_font or all(ord(ch) < 128 for ch in s):
        return s
    ascii_part = re.sub(r"_+", "_", "".join(ch if ord(ch) < 128 else "_" for ch in s)).strip("_")
    h4 = hashlib.sha1(s.encode("utf-8")).hexdigest()[:4]
    if ascii_part and any(ch.isalnum() for ch in ascii_part):
        return f"{ascii_part}_{h4}"
    return f"{fallback_prefix}_{h4}"


def wrap_label(text: str, width: int = 22) -> str:
    s = str(text).strip()
    if len(s) <= width:
        return s
    # Break cleanly on underscores/hyphens/spaces without blind truncation
    tokens = re.split(r"([_\-\s/]+)", s)
    lines: list[str] = []
    cur = ""
    for tok in tokens:
        if len(cur) + len(tok) <= width or not cur:
            cur += tok
        else:
            lines.append(cur.rstrip(" _"))
            cur = tok.lstrip(" _")
    if cur:
        lines.append(cur.rstrip(" _"))
    return "\n".join(lines[:3])


def build_collision_free_group_tick_labels(groups: list[str], has_cjk: bool, width: int = 13) -> dict[str, str]:
    """Build wrapped, distinct tick labels that never collide on shared prefixes (e.g. 'Iris-setosa' vs 'Iris-versicolor')."""
    safe_map = {g: safe_plot_label(g, has_cjk, "grp") for g in groups}
    wrapped: dict[str, str] = {}
    used: set[str] = set()
    for g in groups:
        sg = safe_map[g]
        cand = wrap_label(sg, width=width)
        if cand in used:
            cand = f"{cand}\n[{g[-4:]}]"
        used.add(cand)
        wrapped[g] = cand
    return wrapped


def save_triple_figure(fig: plt.Figure, stem_path: Path) -> tuple[Path, Path, Path]:
    png_p = stem_path.with_suffix(".png")
    svg_p = stem_path.with_suffix(".svg")
    pdf_p = stem_path.with_suffix(".pdf")
    fig.savefig(png_p, dpi=300, bbox_inches="tight", pad_inches=0.14)
    fig.savefig(svg_p, bbox_inches="tight", pad_inches=0.14)
    fig.savefig(pdf_p, bbox_inches="tight", pad_inches=0.14)
    plt.close(fig)
    return png_p, svg_p, pdf_p


def run_stage4_visualize(
    work_dir: Path,
    output_dir: Path,
    plan: dict[str, Any],
) -> dict[str, Any]:
    s3_dir = work_dir / "stage3"
    s4_dir = work_dir / "stage4"
    s4_dir.mkdir(parents=True, exist_ok=True)
    fig_dir = output_dir / "figures"
    fig_dir.mkdir(parents=True, exist_ok=True)

    has_cjk = configure_matplotlib_fonts()
    df, _, s2_meta = read_cleaned_analytical_table(work_dir)
    s3_meta = json.loads((s3_dir / "stage3_stats_results.json").read_text(encoding="utf-8"))

    roles = s3_meta.get("roles", {})
    num_cols: list[str] = roles.get("numeric_features", [])
    stage2_eligible_cols: list[str] = roles.get("stage2_eligible_columns", list(num_cols))
    group_col: str | None = roles.get("group_column")
    group_comps: list[dict[str, Any]] = s3_meta.get("group_comparisons", [])
    z_prof_doc: dict[str, Any] = s3_meta.get("standardized_profiles") or {}
    z_profiles: dict[str, Any] = z_prof_doc.get("features", {})
    ols_res: dict[str, Any] | None = s3_meta.get("ols_regression")
    age_strata: dict[str, Any] | None = s3_meta.get("age_strata_summary")
    corrs: list[dict[str, Any]] = s3_meta.get("correlations", [])
    cohorts: dict[str, dict[str, Any]] = s3_meta.get("cohort_descriptors", {})
    skipped_map: dict[str, str] = {
        str(sk.get("column")): str(sk.get("reason", "skipped"))
        for sk in s3_meta.get("skipped_columns", [])
        if isinstance(sk, dict) and sk.get("column")
    }
    primary_focus_feat = str(plan.get("primary_plot_feature") or "").strip()

    if group_col and group_col in df.columns:
        df[group_col] = df[group_col].map(lambda v: np.nan if pd.isna(v) else clean_group_label_str(v))

    figures_manifest: list[dict[str, Any]] = []
    feature_figure_index: dict[str, list[str]] = {}
    artifacts: list[Path] = []
    exceptions: list[dict[str, Any]] = []

    if len(df) < 2 or not num_cols:
        manifest_doc = {
            "stage": "visualize",
            "timestamp": utc_now_iso(),
            "skipped_reason": "insufficient_rows_or_numeric_columns",
            "expected_figure_ids": [],
            "feature_figure_index": {},
            "figures": [],
            "exceptions": [
                {
                    "stage": "visualize",
                    "code": "VISUALIZATION_SKIPPED_EMPTY_DATA",
                    "severity": "warning",
                    "detail": f"Skipped plotting because cleaned_n={len(df)} or numeric_features={len(num_cols)}.",
                }
            ],
        }
        mp = s4_dir / "plot_manifest.json"
        atomic_write_json(mp, manifest_doc)
        return {"artifacts": [mp], "summary": {"figures_generated": 0}}

    expected_figure_ids: list[str] = []

    if group_col and group_comps:
        # Canonical group ordering & STABLE group color map across ALL figures and facets!
        canonical_groups = sorted(list(s3_meta.get("group_counts", {}).keys()))
        if not canonical_groups:
            canonical_groups = sorted({g for gc in group_comps for g in gc.get("included_groups", [])})
        group_color_map = {g: OKABE_ITO[idx % len(OKABE_ITO)] for idx, g in enumerate(canonical_groups)}
        group_tick_map = build_collision_free_group_tick_labels(canonical_groups, has_cjk, width=13)

        # Panel B & A ordered strictly by BH-FDR adjusted p-value (smallest BH-p at top)
        ordered_comps = sorted(group_comps, key=lambda x: (float(x["adj_p_bh"]), -abs(float(x["effect_size"]))))
        n_feats = len(ordered_comps)
        fig_h = max(6.0, 0.44 * n_feats + 2.2)

        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15.2, fig_h), dpi=300, gridspec_kw={"width_ratios": [1.05, 1.15]})
        rev_comps = ordered_comps[::-1]  # bottom-to-top so smallest BH-p renders at TOP row
        y_pos = np.arange(n_feats, dtype=float)

        # --- Panel A: Unconnected Pooled Z-Score Intervals (true gaps for absent groups, open circles for singletons) ---
        ax1.axvline(0.0, color="#333333", linestyle="--", linewidth=1.0, alpha=0.7)
        offsets = np.linspace(-0.23, 0.23, num=max(1, len(canonical_groups)))
        fig1_facets: list[dict[str, Any]] = []

        for idx_g, gname in enumerate(canonical_groups):
            col_hex = group_color_map[gname]
            reg_xs: list[float] = []
            reg_ys: list[float] = []
            reg_errs: list[float] = []
            sing_xs: list[float] = []
            sing_ys: list[float] = []

            for yi, comp_item in enumerate(rev_comps):
                fc = comp_item["feature"]
                g_z = z_profiles.get(fc, {}).get("groups", {}).get(gname)
                if not isinstance(g_z, dict) or int(g_z.get("n", 0)) == 0:
                    # Group absent for this feature -> render true gap (plot NOTHING, never z=0!)
                    continue
                zm = float(g_z["z_mean"])
                zlo = g_z.get("z_ci95_low")
                zhi = g_z.get("z_ci95_high")
                if int(g_z.get("n", 0)) == 1 or zlo is None or zhi is None:
                    sing_xs.append(zm)
                    sing_ys.append(yi + offsets[idx_g])
                else:
                    reg_xs.append(zm)
                    reg_ys.append(yi + offsets[idx_g])
                    reg_errs.append(0.5 * (float(zhi) - float(zlo)))

            g_total_cnt = int(s3_meta.get("group_counts", {}).get(gname, 0))
            lbl_g = f"{safe_plot_label(gname, has_cjk, 'grp')} (table n={g_total_cnt})"
            if reg_xs:
                # Unconnected interval marks (`fmt="o"`, NO connecting line across unrelated features!)
                ax1.errorbar(
                    reg_xs,
                    reg_ys,
                    xerr=reg_errs,
                    fmt="o",
                    color=col_hex,
                    markersize=5.2,
                    capsize=2.6,
                    linewidth=1.35,
                    alpha=0.92,
                    label=lbl_g,
                )
            if sing_xs:
                ax1.scatter(
                    sing_xs,
                    sing_ys,
                    marker="o",
                    facecolors="none",
                    edgecolors=col_hex,
                    s=34,
                    linewidths=1.4,
                    label=lbl_g if not reg_xs else None,
                )

        y_labels_a: list[str] = []
        for comp_item in rev_comps:
            fc = comp_item["feature"]
            ctok = comp_item["metric_token"]
            zp_coh = cohorts.get(f"zprof.{ctok}", cohorts.get(f"desc.{ctok}", {}))
            f_n = int(zp_coh.get("n", comp_item["valid_n"]))
            star_pf = "* " if (primary_focus_feat and fc == primary_focus_feat) else ""
            y_labels_a.append(f"{star_pf}{wrap_label(safe_plot_label(fc, has_cjk, 'f'), 22)} (n={f_n})")
            fig1_facets.append(
                {
                    "facet_id": f"panel_a_zprofile_{ctok}",
                    "panel": "A",
                    "feature": fc,
                    "cohort_id": str(zp_coh.get("cohort_id", f"zprof.{ctok}")),
                    "cohort_metric_id": str(zp_coh.get("cohort_metric_id", f"zprof.{ctok}.pooled_n")),
                    "plotted_n": f_n,
                    "expected_n": f_n,
                    "group_counts": zp_coh.get("group_counts", {}),
                    "singleton_groups": zp_coh.get("singleton_groups", []),
                    "absent_groups": zp_coh.get("absent_groups", []),
                    "plotted_row_digest": zp_coh.get("row_digest", ""),
                }
            )

        ax1.set_yticks(y_pos)
        ax1.set_yticklabels(y_labels_a, fontsize=8.6)
        ax1.set_xlabel("Pooled Standardized Z-Score (Group Mean ± 95% t-CI; open circle = singleton n=1)", fontsize=9.4)
        ax1.set_title(
            f"A. Unconnected Standardized Group Intervals by {safe_plot_label(group_col, has_cjk, 'group')}\n"
            f"(Ordered by smallest BH-FDR adjusted p; common SD units)",
            fontsize=9.8,
            fontweight="bold",
            linespacing=1.32,
            pad=8,
        )
        ax1.grid(True, linestyle="--", alpha=0.32)
        ax1.legend(loc="best", frameon=True, fontsize=8.0)

        # --- Panel B: -log10(BH-FDR p) Bars on Common Statistical Axis + Reserved Typed Effect Text Column ---
        neglog_vals = [-math.log10(max(1e-300, min(1.0, float(x["adj_p_bh"])))) for x in rev_comps]
        sig_colors = [
            OKABE_ITO[1] if (primary_focus_feat and x["feature"] == primary_focus_feat) else (OKABE_ITO[0] if x["adj_p_bh"] < 0.05 else "#888888")
            for x in rev_comps
        ]
        ax2.barh(y_pos, neglog_vals, color=sig_colors, alpha=0.86, height=0.60)
        thresh_x = -math.log10(0.05)
        ax2.axvline(thresh_x, color="#D55E00", linestyle=":", linewidth=1.3, label="BH-FDR = 0.05")
        ax2.set_yticks(y_pos)
        ax2.set_yticklabels([wrap_label(safe_plot_label(x["feature"], has_cjk, "f"), 22) for x in rev_comps], fontsize=8.6)
        ax2.set_xlabel("Omnibus Evidence Strength: -log10(BH-FDR Adjusted p)", fontsize=9.4)
        ax2.set_title(
            f"B. BH-FDR Adjusted Significance & Typed Effect Estimates ({n_feats} features)\n"
            f"(Ordered by smallest BH-adjusted p; dashed line: FDR = 0.05)",
            fontsize=9.8,
            fontweight="bold",
            linespacing=1.32,
            pad=8,
        )
        ax2.grid(axis="x", linestyle="--", alpha=0.35)

        eff_short_map = {
            "eta_squared": "eta²",
            "epsilon_squared": "eps²",
            "Hedges_g": "g",
            "signed_rank_biserial_r": "r_rb",
            "rank_biserial_r": "r_rb",
        }
        max_bar = max([thresh_x] + neglog_vals)
        # Reserve explicit layout coordinate space on the right for the typed effect-estimate column!
        ax2.set_xlim(0, max_bar * 1.66 + 1.6)
        text_x_pad = max_bar * 0.02 + 0.08
        for yi, x_item in enumerate(rev_comps):
            ctok = x_item["metric_token"]
            inf_coh = cohorts.get(f"infer.{ctok}", {})
            e_abbr = eff_short_map.get(str(x_item.get("effect_size_name", "")), "eff")
            ax2.text(
                neglog_vals[yi] + text_x_pad,
                yi,
                f"{e_abbr}={format_num(x_item['effect_size'], 2)} | {x_item['stat_name']}={format_num(x_item['statistic'], 1)} | BH-p={format_pval(x_item['adj_p_bh'])}",
                va="center",
                fontsize=7.6,
            )
            fig1_facets.append(
                {
                    "facet_id": f"panel_b_omnibus_{ctok}",
                    "panel": "B",
                    "feature": x_item["feature"],
                    "cohort_id": f"infer.{ctok}",
                    "cohort_metric_id": f"infer.{ctok}.valid_n",
                    "plotted_n": int(x_item["valid_n"]),
                    "expected_n": int(inf_coh.get("n", x_item["valid_n"])),
                    "group_counts": x_item.get("included_group_counts", inf_coh.get("group_counts", {})),
                    "singleton_groups": x_item.get("excluded_singleton_groups", []),
                    "absent_groups": x_item.get("absent_groups", []),
                    "plotted_row_digest": inf_coh.get("row_digest", ""),
                }
            )

        fig.tight_layout(pad=1.4, w_pad=1.8)
        p1_png, p1_svg, p1_pdf = save_triple_figure(fig, fig_dir / "primary_analysis_figure")
        artifacts.extend([p1_png, p1_svg, p1_pdf])

        fig1_id = "fig_01_primary_grouped_zprofile_and_effects"
        expected_figure_ids.append(fig1_id)
        for x in ordered_comps:
            feature_figure_index.setdefault(x["feature"], []).append(fig1_id)

        top_comp = ordered_comps[0]
        ftok_top = top_comp["metric_token"]
        figures_manifest.append(
            {
                "figure_id": fig1_id,
                "topology": "unconnected_pooled_z_intervals_and_bh_fdr_typed_effects",
                "features_covered": [x["feature"] for x in ordered_comps],
                "png_path": str(p1_png.resolve()),
                "svg_path": str(p1_svg.resolve()),
                "pdf_path": str(p1_pdf.resolve()),
                "plotted_n": int(top_comp["valid_n"]),
                "expected_valid_n": int(top_comp["valid_n"]),
                "cohort_id": f"infer.{ftok_top}",
                "cohort_metric_id": f"infer.{ftok_top}.valid_n",
                "group_counts": top_comp.get("included_group_counts", {}),
                "facets": fig1_facets,
                "error_bar_type": "Panel A: Unconnected Group Mean Z-score ± 95% t-CI (absent=gap, singleton n=1=open circle without CI); Panel B: -log10(BH-FDR p) with typed effect column",
                "cited_metric_ids": [f"infer.{x['metric_token']}.adj_p_bh" for x in ordered_comps]
                + [f"infer.{x['metric_token']}.valid_n" for x in ordered_comps],
                "caption": (
                    f"Unconnected pooled Z-score group intervals (± 95% t-CI) and -log10(BH-FDR p) significance ranking with typed "
                    f"effect estimates across all {n_feats} features by {group_col} (per-feature valid N verified per facet)."
                ),
            }
        )

        # --- Grouped Topology Figure 2: Readable 3-Column Raw-Unit Small-Multiples Grid (Paginated if > 15 features) ---
        grid_order = list(ordered_comps)
        if primary_focus_feat:
            grid_order.sort(key=lambda x: (0 if x["feature"] == primary_focus_feat else 1))

        page_size = 15  # 13 Wine features fit cleanly on 1 wide 5x3 page; >15 paginates automatically!
        pages = [grid_order[i : i + page_size] for i in range(0, len(grid_order), page_size)]
        rng = np.random.default_rng(42)

        for page_idx, page_comps in enumerate(pages, start=1):
            n_p = len(page_comps)
            ncols_grid = min(3, max(2, n_p))
            nrows_grid = math.ceil(n_p / ncols_grid)
            fig_grid, axes_grid = plt.subplots(
                nrows_grid,
                ncols_grid,
                figsize=(4.55 * ncols_grid, 3.45 * nrows_grid + 0.55),
                dpi=300,
                squeeze=False,
            )
            page_facets: list[dict[str, Any]] = []

            for idx_f, comp_f in enumerate(page_comps):
                r_i, c_i = divmod(idx_f, ncols_grid)
                ax_cell = axes_grid[r_i][c_i]
                fc = comp_f["feature"]
                ctok = comp_f["metric_token"]
                zp_coh = cohorts.get(f"zprof.{ctok}", cohorts.get(f"desc.{ctok}", {}))

                sub_mask = df[group_col].notna() & df[fc].notna()
                sub_f = df.loc[sub_mask]
                pos_all = np.arange(1, len(canonical_groups) + 1)
                facet_g_counts: dict[str, int] = {}
                facet_orig_ids: list[int] = []

                for idx_g, gname in enumerate(canonical_groups):
                    col_hex = group_color_map[gname]
                    x_pos_g = pos_all[idx_g]
                    gdf_cell = sub_f.loc[sub_f[group_col].astype(str) == gname]
                    arr = gdf_cell[fc].to_numpy(dtype=float)
                    gn = int(len(arr))
                    if gn == 0:
                        continue
                    facet_g_counts[gname] = gn
                    if "_orig_row_index" in gdf_cell.columns:
                        facet_orig_ids.extend(int(x) for x in gdf_cell["_orig_row_index"].tolist())

                    if gn >= 2:
                        bp = ax_cell.boxplot(
                            [arr],
                            positions=[x_pos_g],
                            widths=0.44,
                            patch_artist=True,
                            showfliers=False,
                            medianprops={"color": "#111111", "linewidth": 1.5},
                        )
                        for patch in bp["boxes"]:
                            patch.set_facecolor(col_hex)
                            patch.set_alpha(0.28)
                            patch.set_edgecolor(col_hex)
                        jitter = rng.uniform(-0.13, 0.13, size=gn)
                        ax_cell.scatter(
                            np.full(gn, x_pos_g) + jitter,
                            arr,
                            s=14 if len(sub_f) <= 220 else 8,
                            color=col_hex,
                            alpha=0.70,
                            edgecolors="none",
                        )
                        gm = float(np.mean(arr))
                        gsd = float(np.std(arr, ddof=1))
                        if gsd > 1e-15:
                            ci_h = float(stats.t.ppf(0.975, gn - 1)) * (gsd / math.sqrt(gn))
                            ax_cell.errorbar(
                                [x_pos_g + 0.25],
                                [gm],
                                yerr=[ci_h],
                                fmt="D",
                                color="#111111",
                                markersize=3.8,
                                capsize=2.3,
                                linewidth=1.05,
                            )
                        else:
                            ax_cell.scatter([x_pos_g + 0.25], [gm], marker="D", color="#111111", s=16)
                    else:
                        # Singleton group (n=1): plot open circle without boxplot or CI bar!
                        ax_cell.scatter(
                            [x_pos_g],
                            [float(arr[0])],
                            marker="o",
                            facecolors="none",
                            edgecolors=col_hex,
                            s=42,
                            linewidths=1.5,
                        )

                facet_n = int(sum(facet_g_counts.values()))
                u_str = s3_meta["descriptives"].get(fc, {}).get("unit", "")
                u_txt = f"{safe_plot_label(u_str, has_cjk, 'u')}, " if u_str else ""
                tick_lbls = [
                    f"{group_tick_map[g]}\n(n={facet_g_counts.get(g, 0)})"
                    for g in canonical_groups
                ]
                ax_cell.set_xticks(pos_all)
                ax_cell.set_xticklabels(tick_lbls, fontsize=7.8)
                ax_cell.set_xlim(0.4, len(canonical_groups) + 0.65)
                focus_tag = "[Primary] " if (primary_focus_feat and fc == primary_focus_feat) else ""
                feat_wrapped = wrap_label(f"{focus_tag}{safe_plot_label(fc, has_cjk, 'f')}", width=26)
                ax_cell.set_title(
                    f"{feat_wrapped} ({u_txt}n={facet_n})\n{comp_f['stat_name']}={format_num(comp_f['statistic'], 2)}, BH-p={format_pval(comp_f['adj_p_bh'])}",
                    fontsize=8.9,
                    fontweight="bold",
                    linespacing=1.28,
                    pad=6,
                )
                ax_cell.grid(axis="y", linestyle="--", alpha=0.3)

                page_facets.append(
                    {
                        "facet_id": f"raw_dist_{ctok}",
                        "feature": fc,
                        "cohort_id": str(zp_coh.get("cohort_id", f"zprof.{ctok}")),
                        "cohort_metric_id": str(zp_coh.get("cohort_metric_id", f"zprof.{ctok}.pooled_n")),
                        "plotted_n": facet_n,
                        "expected_n": int(zp_coh.get("n", facet_n)),
                        "group_counts": facet_g_counts,
                        "singleton_groups": zp_coh.get("singleton_groups", []),
                        "absent_groups": zp_coh.get("absent_groups", []),
                        "plotted_row_digest": row_locator_digest(facet_orig_ids) if facet_orig_ids else zp_coh.get("row_digest", ""),
                    }
                )

            for empty_idx in range(n_p, nrows_grid * ncols_grid):
                r_i, c_i = divmod(empty_idx, ncols_grid)
                axes_grid[r_i][c_i].axis("off")

            # Shared figure-level mark & stable group color legend
            legend_handles: list[Any] = [
                mpatches.Patch(facecolor=group_color_map[g], alpha=0.45, edgecolor=group_color_map[g], label=safe_plot_label(g, has_cjk, "grp"))
                for g in canonical_groups
            ] + [
                mlines.Line2D([], [], color="#111111", marker="D", markersize=4.5, linestyle="-", label="Group Mean ± 95% t-CI"),
                mlines.Line2D([], [], color="#555555", marker="o", markersize=6, markerfacecolor="none", linestyle="None", label="Singleton (n=1, no CI)"),
            ]
            fig_grid.legend(
                handles=legend_handles,
                loc="upper center",
                bbox_to_anchor=(0.5, 1.01),
                ncol=min(6, len(legend_handles)),
                frameon=True,
                fontsize=8.3,
            )
            fig_grid.tight_layout(rect=(0.0, 0.0, 1.0, 0.97), pad=1.2, h_pad=1.6, w_pad=1.3)

            stem_name = "raw_feature_distributions_figure" if page_idx == 1 else f"raw_feature_distributions_page{page_idx}_figure"
            p2_png, p2_svg, p2_pdf = save_triple_figure(fig_grid, fig_dir / stem_name)
            artifacts.extend([p2_png, p2_svg, p2_pdf])

            fig2_id = "fig_02_all_features_raw_unit_distributions" if page_idx == 1 else f"fig_02_page{page_idx}_raw_unit_distributions"
            expected_figure_ids.append(fig2_id)
            for cf_i in page_comps:
                feature_figure_index.setdefault(cf_i["feature"], []).append(fig2_id)

            first_f = page_facets[0]
            figures_manifest.append(
                {
                    "figure_id": fig2_id,
                    "page": page_idx,
                    "total_pages": len(pages),
                    "topology": "independent_raw_axis_3col_boxplot_small_multiples",
                    "features_covered": [x["feature"] for x in page_comps],
                    "png_path": str(p2_png.resolve()),
                    "svg_path": str(p2_svg.resolve()),
                    "pdf_path": str(p2_pdf.resolve()),
                    "plotted_n": first_f["plotted_n"],
                    "expected_valid_n": first_f["expected_n"],
                    "cohort_id": first_f["cohort_id"],
                    "cohort_metric_id": first_f["cohort_metric_id"],
                    "group_counts": first_f["group_counts"],
                    "facets": page_facets,
                    "error_bar_type": "Independent raw-unit axes with stable group colors: Box=Median/IQR, jitter=raw points, black diamond=Mean ± 95% t-CI, open circle=singleton n=1",
                    "cited_metric_ids": [f"zprof.{x['metric_token']}.pooled_n" for x in page_comps] + [f"infer.{x['metric_token']}.stat" for x in page_comps],
                    "caption": (
                        f"Raw-unit independent-scale distributions (page {page_idx}/{len(pages)}) covering {len(page_comps)} features "
                        f"across {group_col} with stable group colors and per-feature sample sizes."
                    ),
                }
            )

    elif ols_res:
        # --- Regression Topology Figure 1: 4-Panel OLS Diagnostics (Equal-Aspect Obs vs Fitted, Forest, Cook's D Resids, Studentized Q-Q) ---
        tcol = ols_res["target"]
        pcols = ols_res["predictors"]
        fitted_ids = set(ols_res.get("fitted_orig_row_indices", []))
        if fitted_ids and "_orig_row_index" in df.columns:
            sub_df_full = df.loc[df["_orig_row_index"].isin(fitted_ids)].copy()
        else:
            sub_df_full = df.loc[df[[tcol] + pcols].apply(pd.to_numeric, errors="coerce").replace([np.inf, -np.inf], np.nan).notna().all(axis=1)].copy()
        sub = sub_df_full[[tcol] + pcols].apply(pd.to_numeric, errors="coerce")
        plotted_n = int(len(sub))
        expected_valid_n = int(ols_res["n"])
        plotted_orig_ids = [int(x) for x in sub_df_full["_orig_row_index"].tolist()] if "_orig_row_index" in sub_df_full.columns else list(range(plotted_n))

        y_obs = sub[tcol].to_numpy(dtype=float)
        coefs = ols_res["coefficients"]
        intercept = float(coefs[0]["estimate"] or 0.0)
        slopes = np.array([float(c["estimate"] or 0.0) for c in coefs[1:]], dtype=float)
        y_pred = intercept + sub[pcols].to_numpy(dtype=float) @ slopes
        resid = y_obs - y_pred

        stored_stud = ols_res.get("internally_studentized_residuals") or []
        valid_stud = np.asarray([float(v) for v in stored_stud if v is not None and math.isfinite(float(v))], dtype=float)
        if len(valid_stud) >= 3:
            qq_resids = valid_stud
            qq_ylabel = "Internally Studentized Residuals e_i / (s * sqrt(1 - h_ii))"
        else:
            resid_sd = float(np.std(resid, ddof=1)) if len(resid) > 1 else 1.0
            qq_resids = resid / max(1e-12, resid_sd)
            qq_ylabel = "Scaled Residuals (e_i / SD; exact/unit-leverage fallback)"

        fig, ((ax1, ax2), (ax3, ax4)) = plt.subplots(2, 2, figsize=(13.8, 10.6), dpi=300)

        # Panel A: Equal-aspect common-limit Observed vs Fitted
        ax1.scatter(y_pred, y_obs, s=16 if plotted_n > 250 else 26, color=OKABE_ITO[0], alpha=0.58, edgecolors="none")
        lo, hi = float(min(np.min(y_pred), np.min(y_obs))), float(max(np.max(y_pred), np.max(y_obs)))
        pad = (hi - lo) * 0.05 if hi > lo else 1.0
        lim_lo, lim_hi = lo - pad, hi + pad
        ax1.plot([lim_lo, lim_hi], [lim_lo, lim_hi], linestyle="--", color=OKABE_ITO[1], linewidth=1.6, label="Identity (y = x)")
        ax1.set_xlim(lim_lo, lim_hi)
        ax1.set_ylim(lim_lo, lim_hi)
        ax1.set_aspect("equal", adjustable="box")
        u_str = s3_meta["descriptives"].get(tcol, {}).get("unit", "")
        u_lbl = f" ({safe_plot_label(u_str, has_cjk, 'u')})" if u_str else ""
        ax1.set_xlabel(f"OLS Fitted {safe_plot_label(tcol, has_cjk, 'target')}{u_lbl}", fontsize=9.6)
        ax1.set_ylabel(f"Observed {safe_plot_label(tcol, has_cjk, 'target')}{u_lbl}", fontsize=9.6)
        mc_doc = ols_res.get("model_comparison")
        cv_sub_txt = (
            f" | Grouped-CV RMSE={format_num(mc_doc['models'][0]['held_out_cv_rmse'], 3)} (log-age: {format_num(mc_doc['models'][1]['held_out_cv_rmse'], 3)})"
            if isinstance(mc_doc, dict) and len(mc_doc.get("models", [])) >= 2
            and all(z.get("held_out_cv_rmse") is not None for z in mc_doc["models"][:2])
            else ""
        )
        ax1.set_title(
            f"A. Observed vs. Fitted {safe_plot_label(tcol, has_cjk, 'target')} (N={plotted_n})\n"
            f"Adj. R²={format_num(ols_res.get('adj_r2'), 4)}, In-Sample RMSE={format_num(ols_res['in_sample_rmse'], 3)}{cv_sub_txt}",
            fontsize=9.3,
            fontweight="bold",
            linespacing=1.32,
            pad=8,
        )
        ax1.grid(True, linestyle="--", alpha=0.35)
        ax1.legend(loc="upper left", fontsize=8.2)

        # Panel B: Standardized Beta Forest Plot (including aliased markers if rank-deficient)
        all_slope_coefs = list(coefs[1:])
        all_slope_coefs.sort(key=lambda c: abs(float(c["std_beta"])) if c.get("std_beta") is not None else -1.0)
        y_idx = np.arange(len(all_slope_coefs))
        se_lbl = "HC3" if str(ols_res.get("se_type_primary", "")).startswith("HC3") else ("OLS" if str(ols_res.get("se_type_primary", "")).startswith("OLS") else "N/A")
        ax2.axvline(0.0, color="#222222", linestyle="--", linewidth=1.1)
        y_pred_labels: list[str] = []
        for yi, c in enumerate(all_slope_coefs):
            p_lbl = wrap_label(safe_plot_label(c["term"], has_cjk, "p"), 22)
            if primary_focus_feat and c["term"] == primary_focus_feat:
                p_lbl = f"* {p_lbl}"
            if not c.get("identifiable") or c.get("std_beta") is None:
                ax2.scatter([0.0], [yi], marker="x", color="#D55E00", s=42, linewidths=1.5)
                y_pred_labels.append(f"{p_lbl} [aliased]")
            else:
                sb = float(c["std_beta"])
                ch = float(c.get("std_ci95_half") or 0.0)
                pval_c = c.get("p_val")
                col_c = OKABE_ITO[2] if (pval_c is not None and float(pval_c) < 0.05) else "#888888"
                ax2.errorbar([sb], [yi], xerr=[ch], fmt="o", color=col_c, markersize=5.6, capsize=3.0, linewidth=1.45)
                y_pred_labels.append(p_lbl)
        ax2.set_yticks(y_idx)
        ax2.set_yticklabels(y_pred_labels, fontsize=8.6)
        ax2.set_xlabel(f"Standardized Conditional Effect (Std. Beta ± 95% {se_lbl} CI)", fontsize=9.5)
        ax2.set_title(
            f"B. Multivariable Standardized Effects (All {len(all_slope_coefs)} Predictors)\n"
            f"(Green: {se_lbl} p < 0.05; Gray: NS; x: non-estimable)",
            fontsize=9.4,
            fontweight="bold",
            linespacing=1.32,
            pad=8,
        )
        ax2.grid(axis="x", linestyle="--", alpha=0.35)

        # Panel C: Residuals vs Fitted + Influential Cook's D Highlights & Row Locators
        inf_diag = ols_res.get("influence_diagnostics", {})
        top_inf = inf_diag.get("top_influential_observations", [])
        cooks_thr = float(inf_diag.get("cooks_distance_threshold_4_over_n", 4.0 / max(1, plotted_n)))
        inf_row1_set = {int(r["row_number_1based"]) for r in top_inf if r.get("cooks_distance") is not None and float(r["cooks_distance"]) > cooks_thr}
        obs_row1 = np.asarray([ri + 1 for ri in plotted_orig_ids], dtype=int)
        is_inf_pt = np.isin(obs_row1, list(inf_row1_set))

        ax3.scatter(y_pred[~is_inf_pt], resid[~is_inf_pt], s=15 if plotted_n > 250 else 24, color=OKABE_ITO[3], alpha=0.50, edgecolors="none", label="Regular obs")
        if bool(np.any(is_inf_pt)):
            ax3.scatter(y_pred[is_inf_pt], resid[is_inf_pt], s=28, color=OKABE_ITO[1], alpha=0.88, label=f"Cook's D > 4/N (n={inf_diag.get('n_influential_cooks_gt_4_over_n', 0)})")
        # Annotate top 3 influential row locators
        row1_to_pos = {int(r1): idx_p for idx_p, r1 in enumerate(obs_row1)}
        for r_inf in top_inf[:3]:
            r1 = int(r_inf["row_number_1based"])
            if r1 in row1_to_pos and r_inf.get("cooks_distance") is not None:
                ip = row1_to_pos[r1]
                ax3.annotate(
                    f"row #{r1}",
                    (float(y_pred[ip]), float(resid[ip])),
                    textcoords="offset points",
                    xytext=(5, 4),
                    fontsize=7.3,
                    color="#B22222",
                )

        ax3.axhline(0.0, color="#111111", linestyle="--", linewidth=1.3)
        bp_txt = (
            f"Koenker-BP LM={format_num(ols_res.get('bp_heteroskedasticity_lm'), 2)} (p={format_pval(ols_res.get('bp_heteroskedasticity_p'))})"
            if ols_res.get("bp_heteroskedasticity_lm") is not None
            else "Heteroskedasticity check N/A"
        )
        ax3.set_xlabel(f"Fitted {safe_plot_label(tcol, has_cjk, 'target')}{u_lbl}", fontsize=9.6)
        ax3.set_ylabel(f"Residual (Observed - Fitted){u_lbl}", fontsize=9.6)
        ax3.set_title(
            f"C. Residuals vs. Fitted & Cook's Distance Influence (N={plotted_n})\n"
            f"{bp_txt} | max Cook's D={format_num(inf_diag.get('max_cooks_distance'), 3)}",
            fontsize=9.3,
            fontweight="bold",
            linespacing=1.32,
            pad=8,
        )
        ax3.grid(True, linestyle="--", alpha=0.35)
        ax3.legend(loc="best", fontsize=7.8)

        # Panel D: Normal Q-Q of Internally Studentized Residuals
        (osm, osr), (qq_slope, qq_int, _) = stats.probplot(qq_resids, dist="norm")
        ax4.scatter(osm, osr, s=15 if len(qq_resids) > 250 else 22, color=OKABE_ITO[0], alpha=0.6, edgecolors="none")
        q_lo, q_hi = float(np.min(osm)), float(np.max(osm))
        ax4.plot([q_lo, q_hi], [qq_slope * q_lo + qq_int, qq_slope * q_hi + qq_int], color=OKABE_ITO[1], linestyle="--", linewidth=1.5)
        sw_txt = (
            f"Shapiro-Wilk W={format_num(ols_res.get('residual_shapiro_w'), 4)} (p={format_pval(ols_res.get('residual_shapiro_p'))})"
            if ols_res.get("residual_shapiro_w") is not None
            else "Shapiro-Wilk N/A"
        )
        ax4.set_xlabel("Theoretical Standard Normal Quantiles", fontsize=9.6)
        ax4.set_ylabel(qq_ylabel, fontsize=8.8)
        ax4.set_title(f"D. Studentized Residual Q-Q Diagnostic (n={len(qq_resids)})\n{sw_txt}", fontsize=9.4, fontweight="bold", linespacing=1.32, pad=8)
        ax4.grid(True, linestyle="--", alpha=0.35)

        fig.tight_layout(pad=1.6, h_pad=2.4, w_pad=1.8)
        p1_png, p1_svg, p1_pdf = save_triple_figure(fig, fig_dir / "primary_analysis_figure")
        artifacts.extend([p1_png, p1_svg, p1_pdf])

        fig1_id = "fig_01_primary_ols_4panel_diagnostics"
        expected_figure_ids.append(fig1_id)
        for pc in pcols:
            feature_figure_index.setdefault(pc, []).append(fig1_id)

        ols_coh = cohorts.get("ols.primary", {})
        ols_facet = {
            "facet_id": "ols_complete_case_4panel",
            "cohort_id": "ols.primary",
            "cohort_metric_id": "reg.n",
            "plotted_n": plotted_n,
            "expected_n": expected_valid_n,
            "group_counts": {},
            "plotted_row_digest": row_locator_digest(plotted_orig_ids) or ols_coh.get("row_digest", ""),
        }
        cited_ols = ["reg.n", "reg.r2", "reg.rmse"]
        if ols_res.get("adj_r2") is not None:
            cited_ols.append("reg.adj_r2")
        if ols_res.get("classical_f_pval") is not None:
            cited_ols.append("reg.f_pval")

        figures_manifest.append(
            {
                "figure_id": fig1_id,
                "topology": "ols_4panel_equal_aspect_forest_cooks_studentized_qq",
                "predictors_covered": pcols,
                "png_path": str(p1_png.resolve()),
                "svg_path": str(p1_svg.resolve()),
                "pdf_path": str(p1_pdf.resolve()),
                "plotted_n": plotted_n,
                "expected_valid_n": expected_valid_n,
                "cohort_id": "ols.primary",
                "cohort_metric_id": "reg.n",
                "group_counts": {},
                "facets": [ols_facet],
                "error_bar_type": f"Panel A: Equal-aspect common limits; Panel B: Std. beta ± 95% {se_lbl} CI; Panel C: Raw residuals + Cook's D > 4/N locators; Panel D: Internally studentized residuals",
                "cited_metric_ids": cited_ols,
                "caption": (
                    f"Four-panel multivariable OLS diagnostic suite for {tcol} across all {len(pcols)} predictors "
                    f"(complete-case N={plotted_n}, In-Sample RMSE={format_num(ols_res['in_sample_rmse'], 3)}, Cook's D & internally studentized residual checks)."
                ),
            }
        )

        # --- Regression Topology Figure 2: Signed Marginal Dot-Intervals (with Pairwise n) + Log-Age Strata / Pairwise Scatter ---
        target_corrs = [c for c in corrs if c["var_y"] == tcol or c["var_x"] == tcol]
        if target_corrs or age_strata:
            fig_s, (ax_c, ax_a) = plt.subplots(1, 2, figsize=(14.2, 5.8), dpi=300)
            fig2_facets: list[dict[str, Any]] = []
            cited_sec: list[str] = []

            target_corrs.sort(key=lambda c: abs(float(c["spearman_rho"])))
            yc_pos = np.arange(len(target_corrs), dtype=float)
            ax_c.axvline(0.0, color="#222222", linestyle="--", linewidth=1.0)
            y_corr_lbls: list[str] = []

            for yi, c_ent in enumerate(target_corrs):
                p_nm = c_ent["var_x"] if c_ent["var_y"] == tcol else c_ent["var_y"]
                ptok = c_ent["pair_token"]
                c_coh = cohorts.get(f"corr.{ptok}", {})
                pair_n = int(c_ent["n"])
                y_corr_lbls.append(f"{wrap_label(safe_plot_label(p_nm, has_cjk, 'p'), 20)} (n={pair_n})")

                pr = float(c_ent["pearson_r"])
                pci = c_ent.get("pearson_ci95") or [None, None]
                if pci[0] is not None and pci[1] is not None:
                    ax_c.errorbar(
                        [pr],
                        [yi - 0.14],
                        xerr=[[max(0.0, pr - float(pci[0]))], [max(0.0, float(pci[1]) - pr)]],
                        fmt="o",
                        color=OKABE_ITO[0],
                        markersize=4.8,
                        capsize=2.4,
                        linewidth=1.3,
                        label="Pearson r ± 95% Fisher-z CI" if yi == 0 else None,
                    )
                else:
                    ax_c.scatter([pr], [yi - 0.14], color=OKABE_ITO[0], s=22, label="Pearson r" if yi == 0 else None)

                sr = float(c_ent["spearman_rho"])
                sci = c_ent.get("spearman_ci95") or [None, None]
                if sci[0] is not None and sci[1] is not None:
                    ax_c.errorbar(
                        [sr],
                        [yi + 0.14],
                        xerr=[[max(0.0, sr - float(sci[0]))], [max(0.0, float(sci[1]) - sr)]],
                        fmt="s",
                        color=OKABE_ITO[2],
                        markersize=4.6,
                        capsize=2.4,
                        linewidth=1.3,
                        label="Spearman rho ± 95% Bootstrap CI" if yi == 0 else None,
                    )
                else:
                    ax_c.scatter([sr], [yi + 0.14], marker="s", color=OKABE_ITO[2], s=22, label="Spearman rho" if yi == 0 else None)

                cited_sec.append(f"corr.{ptok}.n")
                fig2_facets.append(
                    {
                        "facet_id": f"marginal_corr_{ptok}",
                        "panel": "A",
                        "cohort_id": f"corr.{ptok}",
                        "cohort_metric_id": f"corr.{ptok}.n",
                        "plotted_n": pair_n,
                        "expected_n": int(c_coh.get("n", pair_n)),
                        "group_counts": {},
                        "plotted_row_digest": c_coh.get("row_digest", ""),
                    }
                )

            ax_c.set_yticks(yc_pos)
            ax_c.set_yticklabels(y_corr_lbls, fontsize=8.5)
            ax_c.set_xlim(-1.05, 1.05)
            ax_c.set_xlabel(f"Signed Marginal Correlation with {safe_plot_label(tcol, has_cjk, 'target')} (± 95% CI)", fontsize=9.3)
            ax_c.set_title(
                f"A. Unadjusted Marginal Associations & 95% CIs ({len(target_corrs)} Predictors)",
                fontsize=9.5,
                fontweight="bold",
                pad=8,
            )
            ax_c.legend(loc="best", fontsize=7.9)
            ax_c.grid(axis="x", linestyle="--", alpha=0.35)

            if age_strata and age_strata.get("levels"):
                scol = age_strata["strata_column"]
                levels = age_strata["levels"]
                num_vals = np.asarray([float(lv["stratum_numeric"]) for lv in levels], dtype=float)
                use_log_axis = bool(np.all(num_vals > 0) and (float(np.max(num_vals)) / max(1e-9, float(np.min(num_vals)))) >= 8.0)
                x_coords = np.log10(num_vals) if use_log_axis else num_vals
                min_gap = float(np.min(np.diff(x_coords))) if len(x_coords) > 1 else 1.0
                jit_half = min(0.045, 0.22 * min_gap)

                smask = df[scol].notna() & df[tcol].notna()
                sub_st = df.loc[smask, [scol, tcol]].apply(pd.to_numeric, errors="coerce").dropna()
                st_orig_ids = [int(x) for x in df.loc[sub_st.index, "_orig_row_index"].tolist()] if "_orig_row_index" in df.columns else list(range(len(sub_st)))

                rng_a = np.random.default_rng(42)
                y_span = float(sub_st[tcol].max() - sub_st[tcol].min()) if len(sub_st) > 1 else 10.0
                for li, lv in enumerate(levels):
                    xc = float(x_coords[li])
                    arr_lv = sub_st.loc[sub_st[scol] == lv["stratum_numeric"], tcol].to_numpy(dtype=float)
                    jit = rng_a.uniform(-jit_half, jit_half, size=len(arr_lv))
                    ax_a.scatter(np.full(len(arr_lv), xc) + jit, arr_lv, s=11, color=OKABE_ITO[5], alpha=0.52, edgecolors="none")
                    if not lv["singleton_node"] and lv["ci95_low"] is not None and lv["ci95_high"] is not None:
                        ci_h = 0.5 * (float(lv["ci95_high"]) - float(lv["ci95_low"]))
                        ax_a.errorbar([xc], [lv["mean"]], yerr=[ci_h], fmt="o", color=OKABE_ITO[1], markersize=5.2, capsize=2.8, linewidth=1.45)
                        # Place compact n=... label cleanly alternating above/below mean±CI to avoid crowding
                        y_lbl_pos = float(lv["ci95_high"]) + 0.035 * y_span if (li % 2 == 0) else float(lv["ci95_low"]) - 0.055 * y_span
                        ax_a.text(xc, y_lbl_pos, f"n={lv['n']}", ha="center", va="center", fontsize=7.1, color="#222222")
                    else:
                        ax_a.scatter([xc], [lv["mean"]], marker="o", facecolors="none", edgecolors=OKABE_ITO[1], s=48, linewidths=1.6)
                        ax_a.annotate(
                            f"n={lv['n']}\n(no CI)",
                            (xc, float(lv["mean"])),
                            textcoords="offset points",
                            xytext=(0, 10),
                            ha="center",
                            va="bottom",
                            fontsize=7.3,
                            color="#B22222",
                            fontweight="bold",
                        )

                ax_a.set_xticks(x_coords)
                ax_a.set_xticklabels([str(lv["stratum"]) for lv in levels], rotation=28, ha="right", fontsize=8.1)
                x_pad = 0.55 * min_gap if len(x_coords) > 1 else 0.5
                ax_a.set_xlim(float(x_coords[0]) - x_pad, float(x_coords[-1]) + 1.15 * x_pad)
                ax_a.set_ylim(float(sub_st[tcol].min()) - 0.12 * y_span, float(sub_st[tcol].max()) + 0.12 * y_span)
                axis_kind = "Log10-spaced numeric axis" if use_log_axis else "Numeric axis"
                ax_a.set_xlabel(f"{safe_plot_label(scol, has_cjk, 'strata')} ({axis_kind}; cross-sectional strata, NOT longitudinal)", fontsize=8.9)
                ax_a.set_ylabel(f"{safe_plot_label(tcol, has_cjk, 'target')}{u_lbl}", fontsize=9.4)
                ax_a.set_title(
                    f"B. Cross-Sectional {safe_plot_label(tcol, has_cjk, 'target')} by {safe_plot_label(scol, has_cjk, 'strata')} (N={age_strata['total_n']})\n"
                    f"(Mean ± 95% CI where n>=2; open circle = singleton n=1; Spearman rho={format_num(age_strata.get('spearman_trend_rho'), 3)})",
                    fontsize=9.0,
                    fontweight="bold",
                    linespacing=1.34,
                    pad=8,
                )
                ax_a.grid(axis="y", linestyle="--", alpha=0.35)

                st_coh = cohorts.get("strata.primary", {})
                sec_n = int(len(sub_st))
                sec_coh_id = "strata.primary"
                sec_coh_mid = "strata.total_n"
                cited_sec.append("strata.total_n")
                fig2_facets.append(
                    {
                        "facet_id": "panel_b_cross_sectional_strata",
                        "panel": "B",
                        "cohort_id": sec_coh_id,
                        "cohort_metric_id": sec_coh_mid,
                        "plotted_n": sec_n,
                        "expected_n": int(st_coh.get("n", sec_n)),
                        "group_counts": {lv["stratum"]: lv["n"] for lv in levels},
                        "plotted_row_digest": row_locator_digest(st_orig_ids) or st_coh.get("row_digest", ""),
                    }
                )
            else:
                # Pairwise marginal scatter fallback MUST use the pairwise correlation cohort (NEVER the all-predictor OLS subset!)
                top_corr = target_corrs[-1]
                top_p = top_corr["var_x"] if top_corr["var_y"] == tcol else top_corr["var_y"]
                top_ptok = top_corr["pair_token"]
                pmask_b = df[top_p].notna() & df[tcol].notna()
                sub_pair = df.loc[pmask_b, [top_p, tcol]].apply(pd.to_numeric, errors="coerce").dropna()
                pair_orig_b = [int(x) for x in df.loc[sub_pair.index, "_orig_row_index"].tolist()] if "_orig_row_index" in df.columns else list(range(len(sub_pair)))
                sec_n = int(len(sub_pair))
                sec_coh_id = f"corr.{top_ptok}"
                sec_coh_mid = f"corr.{top_ptok}.n"
                c_coh_b = cohorts.get(sec_coh_id, {})

                ax_a.scatter(sub_pair[top_p], sub_pair[tcol], s=16, color=OKABE_ITO[0], alpha=0.58, edgecolors="none")
                ax_a.set_xlabel(safe_plot_label(top_p, has_cjk, "p"), fontsize=9.4)
                ax_a.set_ylabel(f"{safe_plot_label(tcol, has_cjk, 'target')}{u_lbl}", fontsize=9.4)
                ax_a.set_title(
                    f"B. Unadjusted Marginal Scatter: {safe_plot_label(top_p, has_cjk, 'p')} vs. {safe_plot_label(tcol, has_cjk, 'target')} (Pairwise N={sec_n})\n"
                    f"r={format_num(top_corr['pearson_r'], 3)}, rho={format_num(top_corr['spearman_rho'], 3)}",
                    fontsize=9.1,
                    fontweight="bold",
                    linespacing=1.32,
                    pad=8,
                )
                ax_a.grid(True, linestyle="--", alpha=0.35)
                fig2_facets.append(
                    {
                        "facet_id": f"panel_b_marginal_scatter_{top_ptok}",
                        "panel": "B",
                        "cohort_id": sec_coh_id,
                        "cohort_metric_id": sec_coh_mid,
                        "plotted_n": sec_n,
                        "expected_n": int(c_coh_b.get("n", sec_n)),
                        "group_counts": {},
                        "plotted_row_digest": row_locator_digest(pair_orig_b) or c_coh_b.get("row_digest", ""),
                    }
                )

            fig_s.tight_layout(pad=1.4, w_pad=1.8)
            ps_png, ps_svg, ps_pdf = save_triple_figure(fig_s, fig_dir / "secondary_associations_figure")
            artifacts.extend([ps_png, ps_svg, ps_pdf])

            fig2_id = "fig_02_marginal_associations_and_cross_sectional_strata"
            expected_figure_ids.append(fig2_id)
            figures_manifest.append(
                {
                    "figure_id": fig2_id,
                    "topology": "signed_marginal_intervals_and_log_spaced_cross_sectional_strata",
                    "png_path": str(ps_png.resolve()),
                    "svg_path": str(ps_svg.resolve()),
                    "pdf_path": str(ps_pdf.resolve()),
                    "plotted_n": sec_n,
                    "expected_valid_n": int(cohorts.get(sec_coh_id, {}).get("n", sec_n)),
                    "cohort_id": sec_coh_id,
                    "cohort_metric_id": sec_coh_mid,
                    "group_counts": {},
                    "facets": fig2_facets,
                    "error_bar_type": "Panel A: Pearson Fisher-z & Spearman bootstrap 95% CIs (per-pair n); Panel B: Cross-sectional stratum Mean ± 95% t-CI (n>=2) on numeric/log10 axis",
                    "cited_metric_ids": sorted(set(cited_sec)),
                    "caption": (
                        f"Signed unadjusted marginal correlations (± 95% CIs, pairwise N per predictor) and "
                        f"cross-sectional {tcol} profile (Panel B cohort {sec_coh_mid}={sec_n})."
                    ),
                }
            )

    else:
        feat = primary_focus_feat if (primary_focus_feat and primary_focus_feat in num_cols) else num_cols[0]
        ftok = safe_metric_token(feat)
        vmask = df[feat].notna()
        s_valid = pd.to_numeric(df.loc[vmask, feat], errors="coerce").replace([np.inf, -np.inf], np.nan).dropna()
        orig_d_ids = [int(x) for x in df.loc[s_valid.index, "_orig_row_index"].tolist()] if "_orig_row_index" in df.columns else list(range(len(s_valid)))
        arr_v = s_valid.to_numpy(dtype=float)
        plotted_n = int(len(arr_v))
        expected_valid_n = int(s3_meta["descriptives"][feat]["n"])

        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.4, 5.2), dpi=300)
        ax1.hist(arr_v, bins=min(25, max(8, int(math.sqrt(plotted_n)))), color=OKABE_ITO[0], alpha=0.72, edgecolor="white")
        ax1.axvline(float(np.mean(arr_v)), color=OKABE_ITO[1], linewidth=1.8, label=f"Mean={format_num(float(np.mean(arr_v)), 3)}")
        ax1.axvline(float(np.median(arr_v)), color=OKABE_ITO[2], linestyle="--", linewidth=1.8, label=f"Median={format_num(float(np.median(arr_v)), 3)}")
        ax1.set_xlabel(safe_plot_label(feat, has_cjk, "feat"), fontsize=10)
        ax1.set_ylabel("Count", fontsize=10)
        ax1.set_title(f"A. Distribution of {safe_plot_label(feat, has_cjk, 'feat')} (N={plotted_n})", fontsize=10, fontweight="bold")
        ax1.legend(fontsize=8.5)
        ax1.grid(axis="y", linestyle="--", alpha=0.35)

        ax2.boxplot(arr_v, patch_artist=True, boxprops={"facecolor": OKABE_ITO[0], "alpha": 0.3})
        ax2.set_ylabel(safe_plot_label(feat, has_cjk, "feat"), fontsize=10)
        ax2.set_title("B. Quartile & Tail Summary (Median / IQR)", fontsize=10, fontweight="bold")
        ax2.grid(axis="y", linestyle="--", alpha=0.35)

        fig.tight_layout()
        p1_png, p1_svg, p1_pdf = save_triple_figure(fig, fig_dir / "primary_analysis_figure")
        artifacts.extend([p1_png, p1_svg, p1_pdf])

        fig1_id = "fig_01_primary_distribution_summary"
        expected_figure_ids.append(fig1_id)
        feature_figure_index.setdefault(feat, []).append(fig1_id)
        d_coh = cohorts.get(f"desc.{ftok}", {})
        figures_manifest.append(
            {
                "figure_id": fig1_id,
                "topology": "histogram_and_quartile_boxplot",
                "features_covered": [feat],
                "png_path": str(p1_png.resolve()),
                "svg_path": str(p1_svg.resolve()),
                "pdf_path": str(p1_pdf.resolve()),
                "plotted_n": plotted_n,
                "expected_valid_n": expected_valid_n,
                "cohort_id": f"desc.{ftok}",
                "cohort_metric_id": f"desc.{ftok}.n",
                "group_counts": {},
                "facets": [
                    {
                        "facet_id": f"dist_{ftok}",
                        "cohort_id": f"desc.{ftok}",
                        "cohort_metric_id": f"desc.{ftok}.n",
                        "plotted_n": plotted_n,
                        "expected_n": expected_valid_n,
                        "group_counts": {},
                        "plotted_row_digest": row_locator_digest(orig_d_ids) or d_coh.get("row_digest", ""),
                    }
                ],
                "error_bar_type": "Boxplot: Median and Interquartile Range (Q25-Q75) with 1.5xIQR whiskers",
                "cited_metric_ids": [f"desc.{ftok}.n", f"desc.{ftok}.mean", f"desc.{ftok}.median"],
                "caption": f"Empirical histogram and quartile distribution of {feat} (valid N={plotted_n}).",
            }
        )

    # --- Data Quality & Row-Accounting Audit Figure (Draws from Stage 2's FULL eligible field list including all-null/constant!) ---
    all_null_set = set(s2_meta.get("all_null_columns", []))
    show_cols = list(dict.fromkeys(stage2_eligible_cols or num_cols))[::-1]
    q_fig_h = max(5.4, 0.36 * len(show_cols) + 2.0)
    fig, (ax_w, ax_q) = plt.subplots(1, 2, figsize=(13.8, q_fig_h), dpi=300)
    steps = s2_meta.get("steps", [])
    friendly_step_names = {
        "2.1_empty_rows": "Empty Rows",
        "2.2_primary_key_dedup": "PK Dedup",
        "2.3_feature_replicate_policy": "Replicates",
        "2.4_domain_bounds": "Domain Bounds",
        "2.5_missing_value_handling": "Missing Policy",
        "2.6_outlier_audit": "Outlier Audit",
    }
    stage_labels = ["Raw Input"] + [
        friendly_step_names.get(st["step_id"], st["step_id"].split("_", 1)[-1][:20]) for st in steps
    ]
    stage_counts = [int(s2_meta["raw_row_count"])] + [int(st["after_n"]) for st in steps]
    x_pos = np.arange(len(stage_labels))
    bar_cols = [OKABE_ITO[5]] + [OKABE_ITO[2] if i == len(steps) - 1 else OKABE_ITO[0] for i in range(len(steps))]
    ax_w.bar(x_pos, stage_counts, color=bar_cols, alpha=0.85, width=0.58)
    for xi, cnt in enumerate(stage_counts):
        delta_txt = "" if xi == 0 else f" ({cnt - stage_counts[xi - 1]:+d})"
        ax_w.text(xi, cnt + max(stage_counts) * 0.015 + 0.3, f"{cnt}{delta_txt}", ha="center", va="bottom", fontsize=8)
    ax_w.set_xticks(x_pos)
    ax_w.set_xticklabels(stage_labels, rotation=24, ha="right", fontsize=8.5)
    ax_w.set_ylim(0, max(stage_counts) * 1.16 + 2)
    ax_w.set_ylabel("Row Count (N)", fontsize=10)
    ax_w.set_title(
        f"A. Row-Accounting Waterfall Audit\n(Raw={s2_meta['raw_row_count']} -> Cleaned={s2_meta['cleaned_row_count']}, Dropped={s2_meta['total_dropped_n']})",
        fontsize=9.8,
        fontweight="bold",
        linespacing=1.32,
        pad=10,
    )
    ax_w.grid(axis="y", linestyle="--", alpha=0.35)

    cleaned_n = int(len(df))
    out_sum = s2_meta.get("outlier_summary", {})
    miss_c: list[int] = []
    out_c: list[int] = []
    inlier_c: list[int] = []
    q_ylabels: list[str] = []

    for c in show_cols:
        m_cnt = int(df[c].isna().sum()) if c in df.columns else cleaned_n
        o_cnt = int(out_sum.get(c, {}).get("post_clean_iqr_outlier_n", 0))
        i_cnt = max(0, cleaned_n - m_cnt - o_cnt)
        miss_c.append(m_cnt)
        out_c.append(o_cnt)
        inlier_c.append(i_cnt)

        base_lbl = wrap_label(safe_plot_label(c, has_cjk, "col"), 22)
        if c in all_null_set or skipped_map.get(c) == "all_null":
            q_ylabels.append(f"{base_lbl} [skipped: all-null]")
        elif skipped_map.get(c) == "zero_variance":
            q_ylabels.append(f"{base_lbl} [skipped: constant]")
        elif c in skipped_map:
            q_ylabels.append(f"{base_lbl} [skipped: {skipped_map[c]}]")
        else:
            q_ylabels.append(base_lbl)

    yc = np.arange(len(show_cols))
    ax_q.barh(yc, inlier_c, color=OKABE_ITO[2], alpha=0.85, label="Valid Inlier")
    ax_q.barh(yc, out_c, left=inlier_c, color=OKABE_ITO[4], alpha=0.9, label="Flagged 1.5xIQR Tail")
    ax_q.barh(yc, miss_c, left=np.array(inlier_c) + np.array(out_c), color=OKABE_ITO[1], alpha=0.9, label="Missing (NaN)")
    ax_q.set_yticks(yc)
    ax_q.set_yticklabels(q_ylabels, fontsize=8.5)
    ax_q.set_xlabel(f"Cleaned Dataset Rows (N={cleaned_n})", fontsize=10)
    ax_q.set_title(
        f"B. Stage-2 Field Completeness & Outlier Profile (All {len(show_cols)} Eligible Fields)",
        fontsize=9.6,
        fontweight="bold",
        pad=26,
    )
    ax_q.set_xlim(0, max(1, cleaned_n) * 1.03)
    ax_q.legend(loc="lower center", bbox_to_anchor=(0.5, 1.01), ncol=3, frameon=True, fontsize=7.8)
    ax_q.grid(axis="x", linestyle="--", alpha=0.35)

    fig.tight_layout()
    pq_png, pq_svg, pq_pdf = save_triple_figure(fig, fig_dir / "data_quality_audit_figure")
    artifacts.extend([pq_png, pq_svg, pq_pdf])

    fig3_id = "fig_03_data_quality_waterfall_audit"
    expected_figure_ids.append(fig3_id)
    q_coh = cohorts.get("quality.stage2_columns", {})
    cleaned_orig_ids = [int(x) for x in df["_orig_row_index"].tolist()] if "_orig_row_index" in df.columns else list(range(cleaned_n))
    figures_manifest.append(
        {
            "figure_id": fig3_id,
            "topology": "row_accounting_waterfall_and_stage2_full_column_quality_stack",
            "features_covered": list(show_cols[::-1]),
            "skipped_columns_annotated": skipped_map,
            "png_path": str(pq_png.resolve()),
            "svg_path": str(pq_svg.resolve()),
            "pdf_path": str(pq_pdf.resolve()),
            "plotted_n": cleaned_n,
            "expected_valid_n": cleaned_n,
            "cohort_id": "quality.stage2_columns",
            "cohort_metric_id": "row.cleaned_n",
            "group_counts": {},
            "facets": [
                {
                    "facet_id": "stage2_quality_waterfall_and_columns",
                    "cohort_id": "quality.stage2_columns",
                    "cohort_metric_id": "row.cleaned_n",
                    "plotted_n": cleaned_n,
                    "expected_n": int(q_coh.get("n", cleaned_n)),
                    "group_counts": {},
                    "plotted_row_digest": row_locator_digest(cleaned_orig_ids) or q_coh.get("row_digest", ""),
                }
            ],
            "error_bar_type": "Exact integer row counts (no aggregation error bar)",
            "cited_metric_ids": ["row.raw_n", "row.dropped_n", "row.cleaned_n"],
            "caption": (
                f"Step-by-step cleaning row-accounting waterfall (Raw N={s2_meta['raw_row_count']} to "
                f"Cleaned N={cleaned_n}) and completeness/1.5xIQR outlier profile across all {len(show_cols)} Stage-2 eligible fields (including skipped all-null/constant disclosures)."
            ),
        }
    )

    manifest_doc = {
        "stage": "visualize",
        "timestamp": utc_now_iso(),
        "primary_plot_feature_requested": primary_focus_feat or None,
        "expected_figure_ids": expected_figure_ids,
        "feature_figure_index": feature_figure_index,
        "figures": figures_manifest,
        "exceptions": exceptions,
    }
    manifest_path = s4_dir / "plot_manifest.json"
    atomic_write_json(manifest_path, sanitize_json_value(manifest_doc))
    artifacts.append(manifest_path)

    return {"artifacts": artifacts, "summary": {"figures_generated": len(figures_manifest)}}
