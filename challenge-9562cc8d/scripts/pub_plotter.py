#!/usr/bin/env python3
"""Publication-Grade Scientific Matplotlib Engine, Layout BBox Resolver & Standalone Emitter (v5.0).

v5.0 upgrades from Round-2 (v3) forensic audit:
1. Case-Specific Visual Breakthroughs:
   - Concrete (`multivariate_regression_diagnostics`): Panel `(b)` NEVER connects cross-sectional
     curing-age cohorts with lines or ribbons — renders distinct ordered age positions, raw points,
     IQR ticks, unconnected Mean ± 95% t-CI marks, raw day + per-age `n` labels, and omits interval
     artists on singleton ages (`n=1`); Panel `(c)` uses `MPa⁻¹` density units; Panel `(d)` prints
     explicit paired `n` per predictor; adds `multivariable_adjusted_hc3_forest` for adjusted effects.
   - Bezdek Iris (`small_multiples_grouped_comparison`): keeps all 4 raw-unit (`cm`) panels in
     source-defined order, uses stable short horizontal species labels with reversible lookup + one
     shared legend (showing per-panel counts if missingness differs), and reserves a dedicated
     non-overlapping annotation band above `max(observed_max, ci95_high)` (zero `in_layout=False` risk).
   - Wine (`multiscale_profile_and_rainclouds` & `annotated_correlation_heatmap`): replaces connected
     Z-polyline with a clean horizontal 13-row cultivar dot-and-interval profile (aligned horizontal
     feature names, unconnected group estimates, pooled sample SD + pointwise 95% t-CI, zero reference,
     external shared cultivar key, singleton means without zero-length error bars); correlation heatmap
     selects cell text color strictly by actual `PuOr` cell WCAG luminance contrast (`>= 4.5:1`).
2. Semantic SVG `gid` Tagging & Renderer Layout BBox Auto-Resolver: tags every panel frame, CI segment,
   point estimate, singleton mark, heatmap cell text, tick label, and legend handle with deterministic
   SVG `id`s, checks interior bounding-box overlaps + canvas containment at 350 DPI before saving, and
   generates a 3-column (Original / Grayscale / Deuteranopia) visual contact sheet in `/app/work`.
3. Shared Standalone Replay Kernel & Per-Panel Caption Records: unifies wrapped JSON (`data`/`records`/
   `rows`/`items`), semicolon CSV fallback, pre-clean `drop_exact`, and dynamic statistic recomputation
   inside `plot_reproduce.py`, plus structured per-panel caption records with exact manifest paths.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from PIL import Image

from chart_recommender import SUPPORTED_CHART_TYPES, recommend_chart
from contract_guard import atomic_write_json, sanitize_for_strict_json
from data_profiler import load_scientific_dataset, profile_and_clean_dataframe_with_pre_dedup

# === BEGIN STANDALONE KERNEL ===
import csv
import hashlib
import io
import itertools
import math
import re
import sqlite3
import sys
import textwrap

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.ft2font import FT2Font
from matplotlib.gridspec import GridSpec
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.text import Text
import numpy as np
import pandas as pd
from scipy import stats

# Adapted luminance-separated Okabe-Ito-inspired categorical palette (min ΔL* >= 15.96 across first 4 groups)
ADAPTED_LUMINANCE_PALETTE = [
    "#0A2642",  # Deep Navy (CIE L* = 14.65)
    "#B34700",  # Rust Vermilion (CIE L* = 44.37)
    "#47B0E0",  # Sky Cyan (CIE L* = 67.85)
    "#EDD050",  # Warm Gold (CIE L* = 83.81; paired with dark #1E293B outline)
    "#6E2C5E",  # Deep Plum (CIE L* = 27.6)
    "#007958",  # Bluish Pine (CIE L* = 46.8)
    "#CC79A7",  # Rose Mauve (CIE L* = 60.3)
    "#8ECAE6",  # Pale Ice Blue (CIE L* = 78.7)
]
MARKER_CYCLE = ["o", "s", "^", "D", "v", "P", "X", "*"]
LINESTYLE_CYCLE = ["-", "--", "-.", ":", (0, (5, 1.5)), (0, (3, 1, 1, 1)), (0, (5, 2, 1, 2)), (0, (1.5, 1.5))]
STROKE_DARK = "#1E293B"
KERNEL_SENTINEL_MISSING = {"", "na", "n/a", "null", "none", "nan", "?", "--", "missing", "undefined"}
KERNEL_LEADING_ZERO_RE = re.compile(r"^[+-]?0\d+$")

JOURNAL_PRESETS: dict[str, dict[str, float]] = {
    "single_col": {"width_mm": 85.0, "width_in": 85.0 / 25.4, "base_pt": 7.8, "title_pt": 8.3, "min_pt": 7.0, "dpi": 350.0},
    "one_half_col": {"width_mm": 120.0, "width_in": 120.0 / 25.4, "base_pt": 8.1, "title_pt": 8.7, "min_pt": 7.0, "dpi": 350.0},
    "double_col": {"width_mm": 175.0, "width_in": 175.0 / 25.4, "base_pt": 8.3, "title_pt": 8.9, "min_pt": 7.0, "dpi": 350.0},
}

CJK_FONT_CANDIDATES = [
    "Noto Sans CJK SC",
    "Noto Sans SC",
    "Source Han Sans SC",
    "Source Han Sans CN",
    "WenQuanYi Micro Hei",
    "WenQuanYi Zen Hei",
    "Microsoft YaHei",
    "SimHei",
    "PingFang SC",
    "Hiragino Sans GB",
    "DengXian",
    "Droid Sans Fallback",
    "Arial Unicode MS",
]
LATIN_FONT_CANDIDATES = ["DejaVu Sans", "Arial", "Liberation Sans", "Helvetica"]


def _gid_slug(s: Any) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", str(s)).strip("_")
    return cleaned[:40] if cleaned else "item"


def _kernel_runtime_versions() -> dict[str, str]:
    return {
        "python": sys.version.split()[0],
        "numpy": np.__version__,
        "pandas": pd.__version__,
        "scipy": stats.__name__.split(".")[0] and __import__("scipy").__version__,
        "matplotlib": matplotlib.__version__,
    }


def _kernel_sanitize_json(obj: Any) -> Any:
    if obj is None or isinstance(obj, (str, bool, int)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, dict):
        return {str(k): _kernel_sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_kernel_sanitize_json(v) for v in obj]
    if hasattr(obj, "item") and callable(getattr(obj, "item")):
        try:
            return _kernel_sanitize_json(obj.item())
        except Exception:
            pass
    if hasattr(obj, "tolist") and callable(getattr(obj, "tolist")):
        try:
            return _kernel_sanitize_json(obj.tolist())
        except Exception:
            pass
    return str(obj)


def _kernel_detect_csv_delimiter(sample_text: str, ext: str = ".csv") -> str:
    default_sep = "\t" if ext == ".tsv" else ","
    lines = [ln for ln in sample_text.splitlines() if ln.strip()][:25]
    if not lines:
        return default_sep
    try:
        dialect = csv.Sniffer().sniff("\n".join(lines), delimiters=",\t;|")
        if dialect.delimiter in (",", "\t", ";", "|"):
            return dialect.delimiter
    except Exception:
        pass
    best_sep = default_sep
    best_score = -1.0
    for cand in ("\t", ";", "|", ","):
        counts = [ln.count(cand) for ln in lines]
        min_c, max_c = min(counts), max(counts)
        if max_c == 0:
            continue
        consistency = 2.0 if (min_c == max_c and min_c >= 1) else (1.0 if min_c >= 1 else 0.25)
        score = consistency * float(sum(counts)) / len(lines)
        if score > best_score:
            best_score = score
            best_sep = cand
    return best_sep


def _kernel_parse_wrapped_json(raw_json: Any) -> pd.DataFrame:
    if isinstance(raw_json, list):
        return pd.DataFrame(raw_json)
    if isinstance(raw_json, dict):
        for key in ("data", "records", "rows", "items"):
            if isinstance(raw_json.get(key), list):
                return pd.DataFrame(raw_json[key])
        return pd.DataFrame(raw_json)
    raise ValueError(f"Unsupported JSON root structure: {type(raw_json).__name__}")


def _kernel_raw_token(v: Any) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)) or pd.isna(v):
        return "<RAW_NULL>"
    return f"{type(v).__name__}:{v!r}"


def _kernel_series_stats(arr: np.ndarray) -> dict[str, Any]:
    x = np.asarray(arr, dtype=float)
    x = x[np.isfinite(x)]
    n = int(x.size)
    if n == 0:
        return {
            "n": 0, "mean": None, "sd": None, "sem": None, "ci95_low": None, "ci95_high": None,
            "median": None, "q1": None, "q3": None, "iqr": None, "min": None, "max": None,
            "skewness": None, "shapiro_p": None,
        }
    mean = float(np.mean(x))
    median = float(np.median(x))
    vmin, vmax = float(np.min(x)), float(np.max(x))
    q1, q3 = [float(v) for v in np.percentile(x, [25, 75])]
    iqr = float(q3 - q1)
    sd = float(np.std(x, ddof=1)) if n >= 2 else None
    sem = float(sd / math.sqrt(n)) if (sd is not None and n >= 2) else None
    if n >= 2 and sem is not None:
        if sem > 0:
            tc = float(stats.t.ppf(0.975, df=n - 1))
            ci_lo: float | None = float(mean - tc * sem)
            ci_hi: float | None = float(mean + tc * sem)
        else:
            # Constant zero-variance sample has no meaningful sampling interval; mark None for interval bars
            ci_lo, ci_hi = mean, mean
    else:
        ci_lo, ci_hi = None, None
    skew = float(stats.skew(x, bias=False)) if (n >= 3 and sd is not None and sd > 0) else 0.0
    shapiro_p = None
    if 3 <= n <= 5000 and sd is not None and sd > 0:
        try:
            shapiro_p = float(stats.shapiro(x).pvalue)
        except Exception:
            shapiro_p = None
    return {
        "n": n, "mean": mean, "sd": sd, "sem": sem, "ci95_low": ci_lo, "ci95_high": ci_hi,
        "median": median, "q1": q1, "q3": q3, "iqr": iqr, "min": vmin, "max": vmax,
        "skewness": skew, "shapiro_p": shapiro_p,
    }


def _srgb_to_rel_luminance(rgb: tuple[float, float, float]) -> float:
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return float(0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2])


def _best_text_color_for_rgba(rgba: tuple[float, float, float, float]) -> tuple[str, str, float]:
    """Composite `rgba` over white paper and pick `#FFFFFF` vs `#000000` by exact WCAG contrast (>= 4.58:1 guaranteed)."""
    alpha = float(rgba[3]) if len(rgba) >= 4 else 1.0
    comp = (
        float(rgba[0]) * alpha + (1.0 - alpha),
        float(rgba[1]) * alpha + (1.0 - alpha),
        float(rgba[2]) * alpha + (1.0 - alpha),
    )
    bg_hex = "#{:02X}{:02X}{:02X}".format(
        int(round(np.clip(comp[0], 0.0, 1.0) * 255)),
        int(round(np.clip(comp[1], 0.0, 1.0) * 255)),
        int(round(np.clip(comp[2], 0.0, 1.0) * 255)),
    )
    y_bg = _srgb_to_rel_luminance(comp)
    cr_white = 1.05 / (y_bg + 0.05)
    cr_black = (y_bg + 0.05) / 0.05
    if cr_white >= cr_black:
        return "#FFFFFF", bg_hex, round(cr_white, 3)
    return "#000000", bg_hex, round(cr_black, 3)


def _font_charmap(font_path: str) -> set[int]:
    try:
        return set(FT2Font(font_path).get_charmap().keys())
    except Exception:
        return set()


def configure_publication_fonts(preset_name: str = "double_col", prefer_cjk: bool = False) -> tuple[dict[str, Any], set[int]]:
    preset = JOURNAL_PRESETS.get(preset_name, JOURNAL_PRESETS["double_col"])
    cjk_probe = "科研数据图表均值误差显著性样本分类"
    math_probe = "±≤≥×"

    name_to_paths: dict[str, list[str]] = {}
    for fe in font_manager.fontManager.ttflist:
        name_to_paths.setdefault(fe.name, []).append(fe.fname)

    selected_cjk: str | None = None
    selected_cjk_path: str | None = None
    selected_cjk_cmap: set[int] = set()
    for cand in CJK_FONT_CANDIDATES:
        for fpath in name_to_paths.get(cand, []):
            cmap = _font_charmap(fpath)
            if all(ord(ch) in cmap for ch in cjk_probe):
                selected_cjk = cand
                selected_cjk_path = fpath
                selected_cjk_cmap = cmap
                break
        if selected_cjk:
            break

    if not selected_cjk:
        for fname, paths in name_to_paths.items():
            cmap = _font_charmap(paths[0])
            if all(ord(ch) in cmap for ch in cjk_probe):
                selected_cjk = fname
                selected_cjk_path = paths[0]
                selected_cjk_cmap = cmap
                break

    selected_latin = "DejaVu Sans"
    selected_latin_path: str | None = None
    latin_cmap: set[int] = set()
    for cand in LATIN_FONT_CANDIDATES:
        if cand in name_to_paths:
            selected_latin = cand
            selected_latin_path = name_to_paths[cand][0]
            latin_cmap = _font_charmap(selected_latin_path)
            break

    # Put Latin scientific font (DejaVu Sans, with full Greek + superscript glyphs) first unless CJK text is present!
    use_cjk_primary = bool(prefer_cjk and selected_cjk is not None)
    raw_chain = (
        ([selected_cjk, selected_latin, "DejaVu Sans", "sans-serif"] if use_cjk_primary else [selected_latin] + ([selected_cjk] if selected_cjk else []) + ["DejaVu Sans", "sans-serif"])
    )
    font_chain: list[str] = []
    for fn in raw_chain:
        if fn and fn not in font_chain:
            font_chain.append(fn)

    primary_cmap = selected_cjk_cmap if use_cjk_primary else (latin_cmap or selected_cjk_cmap)
    math_ok = all(ord(ch) in primary_cmap for ch in math_probe) if primary_cmap else True

    base_pt = preset["base_pt"]
    min_pt = preset["min_pt"]
    plt.rcParams.update({
        "font.family": "sans-serif",
        "font.sans-serif": font_chain,
        "font.size": base_pt,
        "axes.titlesize": preset["title_pt"],
        "axes.labelsize": base_pt,
        "xtick.labelsize": max(min_pt, base_pt - 0.7),
        "ytick.labelsize": max(min_pt, base_pt - 0.7),
        "legend.fontsize": max(min_pt, base_pt - 0.8),
        "axes.linewidth": 0.8,
        "grid.linewidth": 0.45,
        "lines.linewidth": 1.2,
        "pdf.fonttype": 42,
        "ps.fonttype": 42,
        "svg.fonttype": "none",
        "axes.unicode_minus": True,
        "figure.facecolor": "white",
        "axes.facecolor": "white",
        "savefig.facecolor": "white",
    })
    prim_name = selected_cjk if use_cjk_primary else selected_latin
    prim_file = selected_cjk_path if use_cjk_primary else selected_latin_path
    info = {
        "selected_primary_font": prim_name,
        "selected_primary_font_file": Path(prim_file or "").name if prim_file else None,
        "cjk_font_name": selected_cjk,
        "cjk_primary_active": use_cjk_primary,
        "cjk_glyph_ready": bool(selected_cjk is not None),
        "math_glyph_ready": math_ok,
        "font_chain": font_chain,
        "base_font_pt": base_pt,
        "min_font_floor_pt": min_pt,
        "pdf_fonttype_setting": 42,
        "svg_fonttype_setting": "none",
    }
    return info, primary_cmap


def _safe_canvas_label(
    text: str,
    covered_codepoints: set[int],
    alias_registry: dict[str, str],
    used_aliases: set[str],
    prefix: str = "Var",
) -> str:
    s = str(text)
    if covered_codepoints:
        # Gracefully normalize superscripts/minus if the active CJK primary font lacks U+207B (`⁻`)
        sup_fallbacks = {
            "⁻¹": "^-1", "⁻²": "^-2", "⁻³": "^-3",
            "⁻": "-", "−": "-", "×": "x",
        }
        if not all((ord(ch) < 128 or ch.isspace() or ord(ch) in covered_codepoints) for ch in s):
            s_norm = s
            for k_u, v_a in sup_fallbacks.items():
                if k_u in s_norm and any(ord(c_u) not in covered_codepoints for c_u in k_u):
                    s_norm = s_norm.replace(k_u, v_a)
            if all((ord(ch) < 128 or ch.isspace() or ord(ch) in covered_codepoints) for ch in s_norm):
                return s_norm
        else:
            return s
    if not covered_codepoints and all(ord(ch) < 128 for ch in s):
        return s
    if s in alias_registry:
        return alias_registry[s]

    ascii_part = "".join(ch if ord(ch) < 128 else " " for ch in s)
    ascii_part = re.sub(r"\s+", " ", ascii_part).strip(" -_:/")
    base_alias = ascii_part if len(re.sub(r"[^A-Za-z0-9]", "", ascii_part)) >= 3 else f"{prefix}_{len(alias_registry) + 1}"
    alias = base_alias
    suffix = 2
    while alias in used_aliases:
        alias = f"{base_alias}_{suffix}"
        suffix += 1
    used_aliases.add(alias)
    alias_registry[s] = alias
    return alias


def _collision_free_short_labels(
    labels: list[str],
    full_originals: list[str],
    max_len: int = 18,
) -> tuple[list[str], dict[str, str]]:
    out: list[str] = []
    lookup: dict[str, str] = {}
    seen: dict[str, int] = {}
    for lbl, orig in zip(labels, full_originals):
        cand = lbl if len(lbl) <= max_len else (lbl[: max_len - 1] + "…")
        if cand in seen and lookup.get(cand) != orig:
            seen[cand] += 1
            cand = f"{lbl[: max_len - 3]}#{seen[cand]}"
        else:
            seen[cand] = 1
        out.append(cand)
        lookup[cand] = orig
    return out, lookup


def _shorten_group_axis_labels(
    raw_groups: list[str],
    max_horizontal_len: int = 12,
) -> tuple[list[str], dict[str, str]]:
    """Create stable, non-rotated short species/group labels (e.g. `Iris-setosa` -> `I. setosa`) with reversible lookup."""
    short: list[str] = []
    lookup: dict[str, str] = {}
    for g in raw_groups:
        s = str(g).strip()
        if s.lower().startswith("iris-") and len(s) > 5:
            cand = f"I. {s[5:]}"
        elif s.lower().startswith("species_") and len(s) > 8 and len(s) > max_horizontal_len:
            cand = f"Sp. {s[8:]}"
        else:
            cand = s
        short.append(cand)
    short_dedup, map_out = _collision_free_short_labels(short, raw_groups, max_len=max_horizontal_len + 2)
    for sk, orig in map_out.items():
        if sk != orig:
            lookup[sk] = orig
    return short_dedup, lookup


def format_p_value(p: float | None) -> str:
    if p is None or not np.isfinite(p):
        return "p = N/A"
    if p < 1e-4:
        return f"p = {p:.2e}"
    return f"p = {p:.4f}"


def p_to_stars(p: float | None) -> str:
    if p is None or not np.isfinite(p):
        return "ns"
    if p < 0.001:
        return "***"
    if p < 0.01:
        return "**"
    if p < 0.05:
        return "*"
    return "ns"


def holm_bonferroni_optional(p_values: list[float | None]) -> list[float | None]:
    valid_idx = [i for i, p in enumerate(p_values) if p is not None and math.isfinite(float(p))]
    m = len(valid_idx)
    out: list[float | None] = [None] * len(p_values)
    if m == 0:
        return out
    valid_ps = [float(p_values[i]) for i in valid_idx]  # type: ignore[arg-type]
    order = np.argsort(valid_ps)
    running_max = 0.0
    for rank, ord_i in enumerate(order):
        orig_i = valid_idx[int(ord_i)]
        val = min(1.0, valid_ps[int(ord_i)] * (m - rank))
        running_max = max(running_max, val)
        out[orig_i] = float(running_max)
    return out


def fisher_z_ci(r: float, n: int) -> tuple[float, float] | None:
    if n <= 3 or not np.isfinite(r):
        return None
    r_clip = max(-0.99999, min(0.99999, float(r)))
    z = np.arctanh(r_clip)
    se = 1.0 / math.sqrt(n - 3)
    return (float(np.tanh(z - 1.959964 * se)), float(np.tanh(z + 1.959964 * se)))


def bonett_wright_spearman_ci(rho: float, n: int) -> tuple[float, float] | None:
    if n <= 3 or not np.isfinite(rho):
        return None
    r_clip = max(-0.99999, min(0.99999, float(rho)))
    z = np.arctanh(r_clip)
    se = math.sqrt((1.0 + 0.5 * (r_clip**2)) / (n - 3))
    return (float(np.tanh(z - 1.959964 * se)), float(np.tanh(z + 1.959964 * se)))


def compute_grouped_tests(
    df: pd.DataFrame,
    group_col: str,
    y_col: str,
    group_order: list[str],
    primary_family: str = "nonparametric_rank_based",
    precomputed_feature_entry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute unified named omnibus & pairwise test records without fake `stat=0, p=1` or U/t mislabeling."""
    sub = df[[group_col, y_col]].dropna()
    g_str = sub[group_col].astype(str)
    all_pairs = [(g, sub.loc[g_str == g, y_col].to_numpy(dtype=float)) for g in group_order]
    all_pairs = [(g, arr[np.isfinite(arr)]) for g, arr in all_pairs]
    valid_pairs = [(g, arr) for g, arr in all_pairs if arr.size >= 2]
    singleton_groups = [g for g, arr in all_pairs if arr.size == 1]

    n_total = int(sum(arr.size for _, arr in valid_pairs))
    k = len(valid_pairs)
    limits: list[str] = []
    if singleton_groups:
        limits.append(f"singleton_groups_excluded_from_omnibus:{singleton_groups}")

    unavail_np = {
        "available": False, "family": "nonparametric_rank_based", "method": None, "statistic_name": None,
        "statistic": None, "p_value": None, "p_raw": None, "effect_size_name": None, "effect_size": None,
        "limitations": limits + [f"insufficient_groups_k={k}"],
    }
    unavail_p = {
        "available": False, "family": "parametric_normal_theory", "method": None, "statistic_name": None,
        "statistic": None, "p_value": None, "p_raw": None, "effect_size_name": None, "effect_size": None,
        "limitations": limits + [f"insufficient_groups_k={k}"],
    }

    res: dict[str, Any] = {
        "n_total": n_total,
        "k_groups_tested": k,
        "primary_inference_family": primary_family,
        "omnibus_nonparametric": unavail_np,
        "omnibus_parametric": unavail_p,
        "feature_wide_omnibus_holm": None,
        "pairwise_holm": [],
    }
    if k < 2 or n_total < 4:
        return res

    vecs = [arr for _, arr in valid_pairs]
    sds = [float(np.std(a, ddof=1)) for a in vecs]
    zero_var = [g for (g, _), sd in zip(valid_pairs, sds) if sd <= 1e-15]
    pooled_u = np.unique(np.concatenate(vecs))

    if pooled_u.size <= 1:
        res["omnibus_nonparametric"] = {
            "available": False, "family": "nonparametric_rank_based",
            "method": "Mann-Whitney U" if k == 2 else "Kruskal-Wallis H",
            "statistic_name": "U" if k == 2 else "H",
            "statistic": None, "p_value": None, "p_raw": None,
            "effect_size_name": "rank_biserial_r" if k == 2 else "epsilon_squared",
            "effect_size": None, "limitations": limits + ["all_observations_identical"],
        }
    elif k == 2:
        try:
            u_stat, u_p = stats.mannwhitneyu(vecs[0], vecs[1], alternative="two-sided")
            if np.isfinite(u_stat) and np.isfinite(u_p):
                rb_r = float(1.0 - (2.0 * float(u_stat)) / (vecs[0].size * vecs[1].size))
                res["omnibus_nonparametric"] = {
                    "available": True, "family": "nonparametric_rank_based",
                    "method": "Mann-Whitney U", "test": "Mann-Whitney U", "statistic_name": "U",
                    "statistic": float(u_stat), "p_value": float(u_p), "p_raw": float(u_p),
                    "effect_size_name": "rank_biserial_r", "effect_size": rb_r, "limitations": limits,
                }
        except Exception:
            pass
    else:
        try:
            h_stat, h_p = stats.kruskal(*vecs)
            if np.isfinite(h_stat) and np.isfinite(h_p):
                eps2 = float(max(0.0, (float(h_stat) - k + 1.0) / max(1.0, n_total - k)))
                res["omnibus_nonparametric"] = {
                    "available": True, "family": "nonparametric_rank_based",
                    "method": "Kruskal-Wallis H", "test": "Kruskal-Wallis H", "statistic_name": "H",
                    "statistic": float(h_stat), "p_value": float(h_p), "p_raw": float(h_p),
                    "effect_size_name": "epsilon_squared", "effect_size": eps2, "limitations": limits,
                }
        except Exception:
            pass

    if len(zero_var) == 0:
        if k == 2:
            try:
                t_stat, t_p = stats.ttest_ind(vecs[0], vecs[1], equal_var=False)
                psd = math.sqrt((np.var(vecs[0], ddof=1) + np.var(vecs[1], ddof=1)) / 2.0)
                if np.isfinite(t_stat) and np.isfinite(t_p) and psd > 1e-15:
                    res["omnibus_parametric"] = {
                        "available": True, "family": "parametric_normal_theory",
                        "method": "Welch two-sample t-test", "test": "Welch two-sample t-test", "statistic_name": "t",
                        "statistic": float(t_stat), "p_value": float(t_p), "p_raw": float(t_p),
                        "effect_size_name": "cohens_d",
                        "effect_size": float((np.mean(vecs[0]) - np.mean(vecs[1])) / psd),
                        "limitations": limits,
                    }
            except Exception:
                pass
        else:
            try:
                f_stat, f_p = stats.f_oneway(*vecs)
                if np.isfinite(f_stat) and np.isfinite(f_p):
                    eta2 = float((float(f_stat) * (k - 1)) / (float(f_stat) * (k - 1) + max(1, n_total - k)))
                    res["omnibus_parametric"] = {
                        "available": True, "family": "parametric_normal_theory",
                        "method": "One-way ANOVA F", "test": "One-way ANOVA F", "statistic_name": "F",
                        "statistic": float(f_stat), "p_value": float(f_p), "p_raw": float(f_p),
                        "effect_size_name": "eta_squared", "effect_size": eta2, "limitations": limits,
                    }
            except Exception:
                pass
    else:
        res["omnibus_parametric"] = {
            "available": False, "family": "parametric_normal_theory",
            "method": "Welch two-sample t-test" if k == 2 else "One-way ANOVA F",
            "statistic_name": "t" if k == 2 else "F",
            "statistic": None, "p_value": None, "p_raw": None,
            "effect_size_name": "cohens_d" if k == 2 else "eta_squared",
            "effect_size": None, "limitations": limits + [f"zero_variance_groups:{zero_var}"],
        }

    if precomputed_feature_entry:
        param_used = (res.get("omnibus_parametric") or {}).get("available") and (
            primary_family == "parametric_normal_theory" or not (res.get("omnibus_nonparametric") or {}).get("available"))
        actual_family = "omnibus_parametric" if param_used else "omnibus_nonparametric"
        res["feature_wide_omnibus_holm"] = {
            "family_size": (precomputed_feature_entry.get(actual_family) or {}).get("holm_family_size",
                precomputed_feature_entry.get("omnibus_holm_family_size", 1)),
            "nonparametric_p_holm_across_features": precomputed_feature_entry.get("nonparametric_p_holm", precomputed_feature_entry.get("kw_p_holm")),
            "parametric_p_holm_across_features": precomputed_feature_entry.get("parametric_p_holm", precomputed_feature_entry.get("anova_p_holm")),
        }

    if k <= 8:
        pre_pairs = (precomputed_feature_entry or {}).get("pairwise_within_feature") or []
        glob_map = {(r["group_a"], r["group_b"]): r for r in pre_pairs}
        use_param = primary_family == "parametric_normal_theory"
        raw_ps: list[float | None] = []
        pair_records: list[dict[str, Any]] = []
        for (g1, a1), (g2, a2) in itertools.combinations(valid_pairs, 2):
            sd1, sd2 = float(np.std(a1, ddof=1)), float(np.std(a2, ddof=1))
            if np.unique(np.concatenate([a1, a2])).size <= 1:
                mw_ok, u_val, pmw_val = False, None, None
            else:
                try:
                    u_s, p_mw = stats.mannwhitneyu(a1, a2, alternative="two-sided")
                    mw_ok = bool(np.isfinite(u_s) and np.isfinite(p_mw))
                    u_val = float(u_s) if mw_ok else None
                    pmw_val = float(p_mw) if mw_ok else None
                except Exception:
                    mw_ok, u_val, pmw_val = False, None, None

            if sd1 <= 1e-15 or sd2 <= 1e-15:
                wt_ok, t_val, pwt_val = False, None, None
            else:
                try:
                    t_s, p_wt = stats.ttest_ind(a1, a2, equal_var=False)
                    wt_ok = bool(np.isfinite(t_s) and np.isfinite(p_wt))
                    t_val = float(t_s) if wt_ok else None
                    pwt_val = float(p_wt) if wt_ok else None
                except Exception:
                    wt_ok, t_val, pwt_val = False, None, None

            chosen_raw = pwt_val if (use_param and wt_ok) else pmw_val
            chosen_method = "Welch two-sample t-test" if (use_param and wt_ok) else ("Mann-Whitney U" if mw_ok else None)
            raw_ps.append(chosen_raw)
            g_entry = glob_map.get((g1, g2)) or glob_map.get((g2, g1)) or {}
            pair_records.append({
                "available": chosen_raw is not None,
                "group_a": g1,
                "group_b": g2,
                "n_a": int(a1.size),
                "n_b": int(a2.size),
                "primary_pairwise_test": chosen_method,
                "mannwhitney_available": mw_ok,
                "mannwhitney_u": u_val,
                "p_raw_mannwhitney": pmw_val,
                "welch_available": wt_ok,
                "welch_t": t_val,
                "p_raw_welch": pwt_val,
                "p_holm_global_across_features": (
                    g_entry.get("p_holm_global_across_all_features_welch")
                    if (use_param and wt_ok)
                    else g_entry.get("p_holm_global_across_all_features_mannwhitney")
                ),
                "global_pairwise_family_size": g_entry.get(
                    "global_welch_family_size" if (use_param and wt_ok) else "global_mannwhitney_family_size",
                    g_entry.get("global_pairwise_family_size")) ,
            })
        adj_ps = holm_bonferroni_optional(raw_ps)
        fam_cnt = sum(1 for p in raw_ps if p is not None)
        for rec, padj in zip(pair_records, adj_ps):
            rec["within_feature_family_size"] = fam_cnt
            rec["p_holm_adjusted"] = padj
            rec["significance"] = p_to_stars(padj)
        res["pairwise_holm"] = pair_records
    return res


def _kernel_recompute_decision_tables(
    df: pd.DataFrame,
    role_summary: dict[str, list[str]],
    decision: dict[str, Any],
) -> dict[str, Any]:
    """Recompute mark-driving statistics dynamically from `df` during standalone replay."""
    dec = json.loads(json.dumps(_kernel_sanitize_json(decision)))
    enc = dec.get("encoding_spec") or {}
    gcol = enc.get("group")
    ycol = enc.get("y")
    cont_cols = list(role_summary.get("continuous_feature_columns") or [])
    prog_cols = list(role_summary.get("ordered_progression_columns") or [])
    pure_cont = [c for c in cont_cols if c not in prog_cols]

    if gcol and gcol in df.columns and cont_cols:
        avail_feats = [c for c in (pure_cont if pure_cont else cont_cols) if c != gcol and c in df.columns]
        g_order = sorted([str(k) for k in df[gcol].dropna().astype(str).unique()])
        ranked_recomp: list[dict[str, Any]] = []
        all_pairs_flat: list[dict[str, Any]] = []
        for feat in avail_feats:
            tb = compute_grouped_tests(df, gcol, feat, g_order)
            onp = tb["omnibus_nonparametric"]
            op = tb["omnibus_parametric"]
            for pr in tb["pairwise_holm"]:
                pr["feature"] = feat
                all_pairs_flat.append(pr)
            ranked_recomp.append({
                "feature": feat,
                "n_analyzed": tb["n_total"],
                "omnibus_nonparametric": onp,
                "omnibus_parametric": op,
                "primary_rank_effect": abs(float(onp["effect_size"])) if (onp.get("available") and onp.get("effect_size") is not None) else None,
                "parametric_effect": abs(float(op["effect_size"])) if (op.get("available") and op.get("effect_size") is not None) else None,
                "nonparametric_p_raw": onp.get("p_raw"),
                "parametric_p_raw": op.get("p_raw"),
                "pairwise_within_feature": tb["pairwise_holm"],
            })
        np_h = holm_bonferroni_optional([d["nonparametric_p_raw"] for d in ranked_recomp])
        p_h = holm_bonferroni_optional([d["parametric_p_raw"] for d in ranked_recomp])
        fam_sz = sum(1 for d in ranked_recomp if d["nonparametric_p_raw"] is not None)
        for d, nh, ph in zip(ranked_recomp, np_h, p_h):
            d["nonparametric_p_holm"] = nh
            d["parametric_p_holm"] = ph
            d["omnibus_holm_family_size"] = fam_sz
        ranked_recomp.sort(
            key=lambda d: (
                0 if d["primary_rank_effect"] is not None else 1,
                -(d["primary_rank_effect"] or 0.0),
                -(d["parametric_effect"] or 0.0),
                d["nonparametric_p_raw"] if d["nonparametric_p_raw"] is not None else 2.0,
            )
        )
        dec["feature_group_effect_ranking"] = ranked_recomp

    if ycol and ycol in df.columns and dec.get("recommended_chart") in ("multivariate_regression_diagnostics", "multivariable_adjusted_hc3_forest"):
        preds_recomp: list[dict[str, Any]] = []
        for col in cont_cols:
            if col == ycol or col not in df.columns or not pd.api.types.is_numeric_dtype(df[col]):
                continue
            sub = df[[col, ycol]].dropna()
            n_p = int(len(sub))
            if n_p >= 4 and np.std(sub[col]) > 1e-15 and np.std(sub[ycol]) > 1e-15:
                rp, pp = stats.pearsonr(sub[col].to_numpy(dtype=float), sub[ycol].to_numpy(dtype=float))
                rs, ps = stats.spearmanr(sub[col].to_numpy(dtype=float), sub[ycol].to_numpy(dtype=float))
                ci_p = fisher_z_ci(float(rp), n_p)
                ci_s = bonett_wright_spearman_ci(float(rs), n_p)
                preds_recomp.append({
                    "feature": col,
                    "n": n_p,
                    "available": True,
                    "association_scope": "unadjusted_marginal_bivariate",
                    "pearson_r": round(float(rp), 5),
                    "pearson_ci95_fisher_z": [round(ci_p[0], 5), round(ci_p[1], 5)] if ci_p else None,
                    "pearson_p": float(pp),
                    "spearman_rho": round(float(rs), 5),
                    "spearman_ci95_bonett_wright": [round(ci_s[0], 5), round(ci_s[1], 5)] if ci_s else None,
                    "spearman_p": float(ps),
                    "abs_assoc": round(max(abs(float(rp)), abs(float(rs))), 5),
                })
        ps_adj = holm_bonferroni_optional([d["spearman_p"] for d in preds_recomp])
        pp_adj = holm_bonferroni_optional([d["pearson_p"] for d in preds_recomp])
        for d, sa, pa in zip(preds_recomp, ps_adj, pp_adj):
            d["holm_family_size"] = len(preds_recomp)
            d["spearman_p_holm"] = sa
            d["pearson_p_holm"] = pa
        preds_recomp.sort(key=lambda d: -d["abs_assoc"])
        dec["target_predictor_ranking"] = preds_recomp
    return dec


def _style_scientific_axes(ax: plt.Axes, grid_axis: str = "y", panel_idx: int = 0) -> None:
    ax.patch.set_gid(f"panel_{panel_idx}_frame")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#334155")
    ax.spines["bottom"].set_color("#334155")
    ax.tick_params(colors="#1E293B", direction="out", length=3.0, width=0.75)
    if grid_axis in ("x", "y", "both"):
        ax.grid(True, axis=grid_axis, linestyle="--", alpha=0.28, color="#94A3B8", zorder=0)


def _set_panel_header(
    ax: plt.Axes,
    panel_id: str,
    title_text: str = "",
    subtitle_stat: str = "",
    panel_idx: int = 0,
    col_frac: float = 1.0,
) -> None:
    """Render wrapped panel header & dedicated statistical subtitle without horizontal layout overflow."""
    header = f"{panel_id}  {title_text}" if (panel_id and title_text) else (panel_id or title_text)
    max_title_chars = max(20, int(round(68 * col_frac)))
    max_sub_chars = max(24, int(round(78 * col_frac)))
    wrapped_header = textwrap.fill(header, width=max_title_chars, break_long_words=False, break_on_hyphens=False) if header else ""
    if subtitle_stat:
        wrapped_sub = textwrap.fill(subtitle_stat, width=max_sub_chars, break_long_words=False, break_on_hyphens=False)
        n_sub_lines = wrapped_sub.count("\n") + 1
        title_pad = 8.5 + 10.2 * n_sub_lines
        t_obj = ax.set_title(wrapped_header, loc="left", fontweight="bold", pad=title_pad)
        t_obj.set_gid(f"panel_{panel_idx}_title")
        sub_t = ax.annotate(
            wrapped_sub,
            xy=(0.0, 1.0),
            xycoords="axes fraction",
            xytext=(0.0, 5.2),
            textcoords="offset points",
            ha="left",
            va="bottom",
            fontsize=max(7.0, plt.rcParams["legend.fontsize"] - (0.3 if col_frac < 0.45 else 0.0)),
            color="#334155",
            annotation_clip=False,
        )
        # Keep vertical space reserved via `ax.set_title(pad=...)` while preventing horizontal subplot collapse
        sub_t.set_in_layout(False)
        sub_t.set_gid(f"panel_{panel_idx}_stat_header")
    elif wrapped_header:
        t_obj = ax.set_title(wrapped_header, loc="left", fontweight="bold", pad=5.5)
        t_obj.set_gid(f"panel_{panel_idx}_title")


def _tag_legend_gids(leg: Any, leg_idx: int = 0) -> None:
    if leg is None:
        return
    leg.set_gid(f"legend_{leg_idx}")
    if leg.get_frame() is not None:
        leg.get_frame().set_gid(f"legend_{leg_idx}_frame")
    handles = getattr(leg, "legend_handles", None) or getattr(leg, "legendHandles", [])
    for hi, h in enumerate(handles):
        if h is not None:
            h.set_gid(f"legend_{leg_idx}_handle_{hi}")
    for ti, txt in enumerate(leg.get_texts()):
        txt.set_gid(f"legend_{leg_idx}_text_{ti}")


def _draw_vertical_point_and_ci(
    ax: plt.Axes,
    x_pos: float,
    mean_val: float,
    ci_low: float | None,
    ci_high: float | None,
    n_obs: int,
    panel_idx: int,
    item_slug: str,
    marker: str = "D",
    face_color: str = "white",
    edge_color: str = STROKE_DARK,
    cap_half_width: float = 0.045,
    zorder: int = 6,
) -> bool:
    """Draw vertical Mean ± 95% CI with explicit SVG `gid`s; omit CI bar completely when `n < 2` or zero-width."""
    has_interval = bool(
        n_obs >= 2
        and ci_low is not None
        and ci_high is not None
        and np.isfinite(ci_low)
        and np.isfinite(ci_high)
        and (ci_high - ci_low) > 1e-15
    )
    if has_interval:
        ci_line, = ax.plot(
            [x_pos, x_pos], [float(ci_low), float(ci_high)],  # type: ignore[arg-type]
            color=edge_color, linewidth=1.1, zorder=zorder,
        )
        ci_line.set_gid(f"panel_{panel_idx}_ci_{item_slug}")
        if cap_half_width > 0:
            ax.plot([x_pos - cap_half_width, x_pos + cap_half_width], [float(ci_low), float(ci_low)], color=edge_color, linewidth=0.95, zorder=zorder)  # type: ignore[arg-type]
            ax.plot([x_pos - cap_half_width, x_pos + cap_half_width], [float(ci_high), float(ci_high)], color=edge_color, linewidth=0.95, zorder=zorder)  # type: ignore[arg-type]
        pt_line, = ax.plot(
            [x_pos], [mean_val], marker=marker, linestyle="none", markersize=4.2,
            markerfacecolor=face_color, markeredgecolor=edge_color, markeredgewidth=0.9, zorder=zorder + 1,
        )
        pt_line.set_gid(f"panel_{panel_idx}_est_{item_slug}")
        return True
    else:
        sg_line, = ax.plot(
            [x_pos], [mean_val], marker="o", linestyle="none", markersize=4.4,
            markerfacecolor="white", markeredgecolor="#B34700", markeredgewidth=1.1, zorder=zorder + 1,
        )
        sg_line.set_gid(f"panel_{panel_idx}_singleton_{item_slug}")
        return False


def _draw_horizontal_point_and_ci(
    ax: plt.Axes,
    y_pos: float,
    est_val: float,
    ci_low: float | None,
    ci_high: float | None,
    has_valid_ci: bool,
    panel_idx: int,
    item_slug: str,
    marker: str = "o",
    color: str = "#0A2642",
    edge_color: str = STROKE_DARK,
    cap_half_height: float = 0.065,
    markersize: float = 4.3,
    zorder: int = 4,
) -> bool:
    """Draw horizontal point-and-interval estimate with explicit SVG `gid`s; omit CI bar when unavailable."""
    draw_ci = bool(
        has_valid_ci
        and ci_low is not None
        and ci_high is not None
        and np.isfinite(ci_low)
        and np.isfinite(ci_high)
        and (ci_high - ci_low) > 1e-15
    )
    if draw_ci:
        ci_line, = ax.plot(
            [float(ci_low), float(ci_high)], [y_pos, y_pos],  # type: ignore[arg-type]
            color=color, linewidth=1.05, zorder=zorder,
        )
        ci_line.set_gid(f"panel_{panel_idx}_ci_{item_slug}")
        if cap_half_height > 0:
            ax.plot([float(ci_low), float(ci_low)], [y_pos - cap_half_height, y_pos + cap_half_height], color=color, linewidth=0.9, zorder=zorder)  # type: ignore[arg-type]
            ax.plot([float(ci_high), float(ci_high)], [y_pos - cap_half_height, y_pos + cap_half_height], color=color, linewidth=0.9, zorder=zorder)  # type: ignore[arg-type]
        pt_line, = ax.plot(
            [est_val], [y_pos], marker=marker, linestyle="none", markersize=markersize,
            markerfacecolor=color, markeredgecolor=edge_color, markeredgewidth=0.6, zorder=zorder + 1,
        )
        pt_line.set_gid(f"panel_{panel_idx}_est_{item_slug}")
        return True
    else:
        sg_line, = ax.plot(
            [est_val], [y_pos], marker=marker, linestyle="none", markersize=markersize,
            markerfacecolor="white", markeredgecolor=color, markeredgewidth=1.1, zorder=zorder + 1,
        )
        sg_line.set_gid(f"panel_{panel_idx}_singleton_{item_slug}")
        return False


def _draw_raincloud_panel(
    ax: plt.Axes,
    df: pd.DataFrame,
    group_col: str,
    y_col: str,
    group_order: list[str],
    cohort_group_totals: dict[str, int],
    y_label: str,
    panel_id: str,
    panel_title: str,
    panel_idx: int,
    cmap_pts: set[int],
    alias_reg: dict[str, str],
    used_aliases: set[str],
    plotted_label_lookup: dict[str, str],
    primary_family: str = "nonparametric_rank_based",
    precomputed_feature_entry: dict[str, Any] | None = None,
    compact: bool = False,
    has_shared_legend: bool = False,
    col_frac: float = 1.0,
) -> dict[str, Any]:
    _style_scientific_axes(ax, grid_axis="y", panel_idx=panel_idx)
    rng = np.random.default_rng(42)
    sub = df[[group_col, y_col]].dropna()
    g_str = sub[group_col].astype(str)

    group_summaries: list[dict[str, Any]] = []
    data_floor = np.inf
    data_ceiling = -np.inf
    total_points_drawn = 0
    any_subsampled = False

    for idx, g in enumerate(group_order):
        vals = sub.loc[g_str == g, y_col].to_numpy(dtype=float)
        vals = vals[np.isfinite(vals)]
        color = ADAPTED_LUMINANCE_PALETTE[idx % len(ADAPTED_LUMINANCE_PALETTE)]
        marker = MARKER_CYCLE[idx % len(MARKER_CYCLE)]
        st = _kernel_series_stats(vals)
        st["group"] = g
        st["color_hex"] = color
        st["marker"] = marker
        st["linestyle"] = "-"
        g_slug = _gid_slug(g)

        if vals.size == 0:
            st["n_points_drawn"] = 0
            st["ci_drawn"] = False
            group_summaries.append(st)
            continue

        lo_bound = min(float(np.min(vals)), float(st["ci95_low"]) if st["ci95_low"] is not None else float(np.min(vals)))
        hi_bound = max(float(np.max(vals)), float(st["ci95_high"]) if st["ci95_high"] is not None else float(np.max(vals)))
        data_floor = min(data_floor, lo_bound)
        data_ceiling = max(data_ceiling, hi_bound)

        if vals.size >= 8 and st["sd"] is not None and st["sd"] > 1e-12:
            try:
                kde = stats.gaussian_kde(vals)
                grid = np.linspace(float(np.min(vals)), float(np.max(vals)), 80)
                dens = kde(grid)
                max_d = float(np.max(dens))
                if max_d > 0:
                    w = (dens / max_d) * 0.27
                    poly = ax.fill_betweenx(grid, idx + 0.06, idx + 0.06 + w, facecolor=color, alpha=0.33, edgecolor=color, linewidth=0.85, zorder=2)
                    poly.set_gid(f"panel_{panel_idx}_violin_{g_slug}")
            except Exception:
                pass

        if vals.size >= 3:
            ax.boxplot(
                [vals],
                positions=[idx],
                widths=0.11,
                showfliers=False,
                patch_artist=True,
                manage_ticks=False,
                boxprops={"facecolor": "white", "edgecolor": STROKE_DARK, "linewidth": 0.85, "zorder": 4},
                medianprops={"color": STROKE_DARK, "linewidth": 1.35, "zorder": 5},
                whiskerprops={"color": STROKE_DARK, "linewidth": 0.8, "zorder": 3},
                capprops={"color": STROKE_DARK, "linewidth": 0.8, "zorder": 3},
            )

        max_pts = 180 if compact else 280
        if vals.size > max_pts:
            sel = np.linspace(0, vals.size - 1, max_pts, dtype=int)
            pts = np.sort(vals)[sel]
            any_subsampled = True
        else:
            pts = vals
        st["n_points_drawn"] = int(pts.size)
        total_points_drawn += int(pts.size)
        jitter = rng.uniform(-0.24, -0.10, size=pts.size)
        sc = ax.scatter(
            np.full(pts.size, float(idx)) + jitter,
            pts,
            s=11.0 if compact else 15.0,
            c=color,
            marker=marker,
            alpha=0.78,
            edgecolors=STROKE_DARK,
            linewidths=0.35,
            zorder=3,
        )
        sc.set_gid(f"panel_{panel_idx}_series_{g_slug}")

        if st["mean"] is not None:
            st["ci_drawn"] = _draw_vertical_point_and_ci(
                ax, float(idx), float(st["mean"]), st["ci95_low"], st["ci95_high"], st["n"],
                panel_idx=panel_idx, item_slug=g_slug, marker="D", face_color="white", edge_color=STROKE_DARK,
            )
        else:
            st["ci_drawn"] = False
        group_summaries.append(st)

    test_res = compute_grouped_tests(
        df, group_col, y_col, group_order,
        primary_family=primary_family,
        precomputed_feature_entry=precomputed_feature_entry,
    )
    sig_pairs = [
        p for p in test_res.get("pairwise_holm", [])
        if p.get("available") and p.get("p_holm_adjusted") is not None and p["p_holm_adjusted"] < 0.05
    ]
    sig_pairs.sort(key=lambda p: p["p_holm_adjusted"])

    span = (data_ceiling - data_floor) if (np.isfinite(data_floor) and np.isfinite(data_ceiling) and data_ceiling > data_floor) else 1.0
    max_brackets = 2 if compact else 3
    drawn_pairs: list[str] = []
    omitted_sig_pairs: list[str] = []
    # Reserve space strictly ABOVE `data_ceiling` (which already includes both observed extrema AND 95% CI upper bounds!)
    cur_y = (data_ceiling if np.isfinite(data_ceiling) else 1.0) + 0.08 * span
    step_y = 0.135 * span
    for b_idx, pair in enumerate(sig_pairs):
        pair_label = f"{pair['group_a']} vs {pair['group_b']} ({pair['significance']}, p_holm={pair['p_holm_adjusted']:.2e})"
        if b_idx >= max_brackets:
            omitted_sig_pairs.append(pair_label)
            continue
        drawn_pairs.append(pair_label)
        i1 = group_order.index(pair["group_a"])
        i2 = group_order.index(pair["group_b"])
        if i1 > i2:
            i1, i2 = i2, i1
        h_tip = 0.025 * span
        br_line, = ax.plot([i1, i1, i2, i2], [cur_y, cur_y + h_tip, cur_y + h_tip, cur_y], color="#334155", linewidth=0.75, zorder=5)
        br_line.set_gid(f"panel_{panel_idx}_bracket_{b_idx}")
        br_txt = ax.text(
            0.5 * (i1 + i2), cur_y + h_tip + 0.010 * span,
            f"{pair['significance']} ({format_p_value(pair['p_holm_adjusted'])})" if not compact else pair["significance"],
            ha="center", va="bottom", fontsize=max(7.0, plt.rcParams["xtick.labelsize"] - 0.3), color="#0F172A",
        )
        br_txt.set_gid(f"panel_{panel_idx}_bracket_txt_{b_idx}")
        cur_y += step_y

    test_res["brackets_drawn_on_panel"] = drawn_pairs
    test_res["additional_significant_pairs_tabulated_only"] = omitted_sig_pairs

    if np.isfinite(data_floor) and np.isfinite(data_ceiling):
        top_headroom = max(cur_y + 0.10 * span, data_ceiling + 0.16 * span)
        bottom_pad = data_floor - 0.07 * span
        if bottom_pad == top_headroom:
            bottom_pad -= 0.5
            top_headroom += 0.5
        ax.set_ylim(bottom_pad, top_headroom)

    # Foreground the test matching `primary_family` in a dedicated non-overlapping header band ABOVE the axes!
    omni_np = test_res.get("omnibus_nonparametric") or {}
    omni_p = test_res.get("omnibus_parametric") or {}
    fg = omni_p if (primary_family == "parametric_normal_theory" and omni_p.get("available")) else (omni_np if omni_np.get("available") else omni_p)
    bg = omni_np if (fg is omni_p) else omni_p
    stat_subtitle = ""
    if fg and fg.get("available"):
        stat_sym = fg.get("statistic_name") or "stat"
        eff_map = {"epsilon_squared": "ε²", "rank_biserial_r": "r_rb", "eta_squared": "η²", "cohens_d": "d"}
        eff_sym = eff_map.get(str(fg.get("effect_size_name")), "eff")
        fw_holm = test_res.get("feature_wide_omnibus_holm") or {}
        p_disp = (
            fw_holm.get("parametric_p_holm_across_features")
            if (fg is omni_p and fw_holm.get("family_size", 1) > 1)
            else (
                fw_holm.get("nonparametric_p_holm_across_features")
                if (fg is omni_np and fw_holm.get("family_size", 1) > 1)
                else fg.get("p_raw")
            )
        )
        p_tag = "p_holm" if (fw_holm.get("family_size", 1) > 1 and p_disp is not None) else "p"
        if col_frac < 0.40:
            p_txt = f"{p_tag}={p_disp:.1e}" if (p_disp is not None and p_disp < 1e-3) else (f"{p_tag}={p_disp:.3f}" if p_disp is not None else "p=N/A")
            stat_subtitle = f"{stat_sym}={fg['statistic']:.1f}, {eff_sym}={fg['effect_size']:.2f}, {p_txt}"
        else:
            p_txt = f"{p_tag}={p_disp:.2e}" if (p_disp is not None and p_disp < 1e-4) else (f"{p_tag}={p_disp:.4f}" if p_disp is not None else "p=N/A")
            stat_subtitle = f"{stat_sym}={fg['statistic']:.2f}, {eff_sym}={fg['effect_size']:.3f}, {p_txt}"
        if not compact and bg and bg.get("available"):
            stat_subtitle += f" | {bg.get('statistic_name')}={bg['statistic']:.2f}"
    else:
        stat_subtitle = "Omnibus test unavailable (constant/singleton groups)"

    safe_raw_groups = [_safe_canvas_label(st["group"], cmap_pts, alias_reg, used_aliases, prefix="Group") for st in group_summaries]
    short_groups, grp_lookup = _shorten_group_axis_labels(safe_raw_groups, max_horizontal_len=11 if compact else 15)
    plotted_label_lookup.update(grp_lookup)

    # Show per-panel `(n=...)` on x-ticks ONLY when there is no shared legend OR panel counts differ from cohort counts!
    counts_differ_from_cohort = any(int(st["n"]) != int(cohort_group_totals.get(st["group"], st["n"])) for st in group_summaries)
    show_tick_counts = (not has_shared_legend) or counts_differ_from_cohort

    max_g_len = max((len(sg) for sg in short_groups), default=0)
    use_diag = bool(len(group_order) >= 5 or max_g_len >= 13)
    ax.set_xticks(range(len(group_order)))
    if show_tick_counts:
        if use_diag:
            xtick_labels = [f"{sg} (n={st['n']})" for sg, st in zip(short_groups, group_summaries)]
            ax.set_xticklabels(xtick_labels, rotation=24, ha="right", rotation_mode="anchor")
        else:
            xtick_labels = [f"{sg}\n(n={st['n']})" for sg, st in zip(short_groups, group_summaries)]
            ax.set_xticklabels(xtick_labels)
    else:
        if use_diag:
            ax.set_xticklabels(short_groups, rotation=24, ha="right", rotation_mode="anchor")
        else:
            ax.set_xticklabels(short_groups)

    for ti, t_lbl in enumerate(ax.get_xticklabels()):
        t_lbl.set_gid(f"panel_{panel_idx}_xtick_{ti}")
    ax.set_xlim(-0.48, len(group_order) - 0.42)
    ylab_obj = ax.set_ylabel(_safe_canvas_label(y_label, cmap_pts, alias_reg, used_aliases, prefix="Metric"))
    ylab_obj.set_gid(f"panel_{panel_idx}_ylabel")

    clean_ptitle = _safe_canvas_label(panel_title, cmap_pts, alias_reg, used_aliases, prefix="Feature") if panel_title else ""
    _set_panel_header(ax, panel_id, clean_ptitle, subtitle_stat=stat_subtitle, panel_idx=panel_idx, col_frac=col_frac)

    n_analyzed = int(sum(st["n"] for st in group_summaries))
    return {
        "panel_id": panel_id,
        "panel_index": panel_idx,
        "panel_type": "raincloud_grouped_comparison",
        "x_col": group_col,
        "y_col": y_col,
        "y_label": y_label,
        "x_scale": "categorical",
        "y_scale": "linear",
        "xlim": [float(ax.get_xlim()[0]), float(ax.get_xlim()[1])],
        "ylim": [float(ax.get_ylim()[0]), float(ax.get_ylim()[1])],
        "zero_baseline_required": False,
        "zero_baseline_satisfied": True,
        "n_plotted": n_analyzed,
        "n_analyzed": n_analyzed,
        "n_points_drawn": total_points_drawn,
        "display_subsampled": any_subsampled,
        "counts_differ_from_cohort_legend": counts_differ_from_cohort,
        "group_summaries": group_summaries,
        "statistical_tests": test_res,
        "colorbar": {"present": False},
    }


def _obb_polygons_overlap(c1: list[tuple[float, float]], c2: list[tuple[float, float]]) -> bool:
    """2D Separating Axis Theorem (SAT) overlap test for two convex 4-corner rectangles."""
    for poly in (c1, c2):
        for i in range(4):
            x1, y1 = poly[i]
            x2, y2 = poly[(i + 1) % 4]
            nx, ny = -(y2 - y1), (x2 - x1)
            norm = math.hypot(nx, ny)
            if norm <= 1e-9:
                continue
            nx /= norm
            ny /= norm
            proj1 = [px * nx + py * ny for px, py in c1]
            proj2 = [px * nx + py * ny for px, py in c2]
            if max(proj1) <= min(proj2) or max(proj2) <= min(proj1):
                return False
    return True


def _collect_and_check_layout_bboxes(fig: plt.Figure) -> dict[str, Any]:
    """Measure oriented pixel bounding boxes of visible text & legend artists at export DPI to verify zero overlaps/clipping."""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    fw, fh = float(fig.bbox.width), float(fig.bbox.height)

    items: list[dict[str, Any]] = []
    violations: list[str] = []

    def _add_box(artist: Any, role: str, scope: str, label: str) -> None:
        if artist is None or not artist.get_visible():
            return
        if isinstance(artist, Text) and str(artist.get_text()).strip() == "":
            return
        try:
            bb = artist.get_window_extent(renderer=renderer)
        except Exception:
            return
        if bb.width <= 0.5 or bb.height <= 0.5 or not (np.isfinite(bb.x0) and np.isfinite(bb.y0)):
            return

        shrink = 1.4
        rot_deg = float(artist.get_rotation()) if isinstance(artist, Text) else 0.0
        rot_mod = rot_deg % 180.0
        if isinstance(artist, Text) and 1.5 <= rot_mod <= 178.5 and abs(rot_mod - 90.0) >= 1.5:
            lines = str(artist.get_text()).splitlines() or [str(artist.get_text())]
            w_unrot = 0.0
            h_unrot = 0.0
            for ln in lines:
                lw, lh, _ = renderer.get_text_width_height_descent(ln, artist.get_fontproperties(), ismath=False)
                w_unrot = max(w_unrot, float(lw))
                h_unrot += float(lh) * 1.08
            cx = 0.5 * float(bb.x0 + bb.x1)
            cy = 0.5 * float(bb.y0 + bb.y1)
            rad = math.radians(rot_deg)
            ux, uy = math.cos(rad), math.sin(rad)
            vx, vy = -uy, ux
            hw = max(0.8, 0.5 * w_unrot - shrink)
            hh = max(0.8, 0.5 * h_unrot - shrink)
            obb = [
                (cx - hw * ux - hh * vx, cy - hw * uy - hh * vy),
                (cx + hw * ux - hh * vx, cy + hw * uy - hh * vy),
                (cx + hw * ux + hh * vx, cy + hw * uy + hh * vy),
                (cx - hw * ux + hh * vx, cy - hw * uy + hh * vy),
            ]
        else:
            x0s = float(bb.x0) + shrink
            y0s = float(bb.y0) + shrink
            x1s = max(x0s + 0.5, float(bb.x1) - shrink)
            y1s = max(y0s + 0.5, float(bb.y1) - shrink)
            obb = [(x0s, y0s), (x1s, y0s), (x1s, y1s), (x0s, y1s)]

        rec = {
            "role": role,
            "scope": scope,
            "label": str(label)[:48],
            "bbox_px": [round(float(bb.x0), 2), round(float(bb.y0), 2), round(float(bb.x1), 2), round(float(bb.y1), 2)],
            "obb_px": obb,
        }
        items.append(rec)
        # Check canvas containment (allow 1.5 px anti-aliasing tolerance)
        if bb.x0 < -1.5 or bb.y0 < -1.5 or bb.x1 > fw + 1.5 or bb.y1 > fh + 1.5:
            violations.append(
                f"canvas_clip:{role}:{rec['label']} bbox={rec['bbox_px']} outside [0, 0, {fw:.1f}, {fh:.1f}]"
            )

    for li, leg in enumerate(fig.legends):
        _add_box(leg.get_frame(), "figure_legend", f"fig_leg_{li}", f"fig_legend_{li}")

    for ai, ax in enumerate(fig.axes):
        if not ax.get_visible():
            continue
        scope = f"ax_{ai}"
        _add_box(ax.title, "title", scope, ax.get_title())
        _add_box(ax.xaxis.label, "xlabel", scope, ax.get_xlabel())
        _add_box(ax.yaxis.label, "ylabel", scope, ax.get_ylabel())
        if ax.get_legend() is not None:
            _add_box(ax.get_legend().get_frame(), "axes_legend", scope, f"{scope}_legend")
        xlo, xhi = sorted([float(ax.get_xlim()[0]), float(ax.get_xlim()[1])])
        ylo, yhi = sorted([float(ax.get_ylim()[0]), float(ax.get_ylim()[1])])
        for ti, xtick in enumerate(ax.xaxis.get_major_ticks()):
            loc_x = float(xtick.get_loc())
            if xlo - 1e-9 <= loc_x <= xhi + 1e-9:
                _add_box(xtick.label1, "xtick", scope, f"xt_{ti}:{xtick.label1.get_text()}")
        for ti, ytick in enumerate(ax.yaxis.get_major_ticks()):
            loc_y = float(ytick.get_loc())
            if ylo - 1e-9 <= loc_y <= yhi + 1e-9:
                _add_box(ytick.label1, "ytick", scope, f"yt_{ti}:{ytick.label1.get_text()}")
        for ti, txt in enumerate(ax.texts):
            gid = txt.get_gid() or ""
            r_kind = "hmcell" if "_hmcell_" in gid else "annotation"
            _add_box(txt, r_kind, scope, f"{r_kind}_{ti}:{txt.get_text()}")

    def _aabb_overlap_area(b1: list[float], b2: list[float], shrink: float = 1.4) -> float:
        ix0 = max(b1[0] + shrink, b2[0] + shrink)
        iy0 = max(b1[1] + shrink, b2[1] + shrink)
        ix1 = min(b1[2] - shrink, b2[2] - shrink)
        iy1 = min(b1[3] - shrink, b2[3] - shrink)
        if ix1 <= ix0 or iy1 <= iy0:
            return 0.0
        return float((ix1 - ix0) * (iy1 - iy0))

    n_it = len(items)
    for i in range(n_it):
        a = items[i]
        for j in range(i + 1, n_it):
            b = items[j]
            roles_pair = {a["role"], b["role"]}
            is_leg_collision = ("figure_legend" in roles_pair or "axes_legend" in roles_pair) and bool(
                roles_pair & {"xtick", "ytick", "xlabel", "ylabel", "title", "annotation", "hmcell"}
            )
            is_same_tick_collision = (a["scope"] == b["scope"]) and (a["role"] == b["role"]) and (a["role"] in ("xtick", "ytick", "hmcell"))
            is_structural_collision = (
                "hmcell" not in roles_pair
                and "figure_legend" not in roles_pair
                and "axes_legend" not in roles_pair
                and (a["scope"] != b["scope"] or (a["role"] != b["role"] and not (roles_pair == {"xtick", "ytick"})))
            )
            if is_leg_collision or is_same_tick_collision or is_structural_collision:
                aabb_ov = _aabb_overlap_area(a["bbox_px"], b["bbox_px"], shrink=1.4)
                if aabb_ov > 9.0 and _obb_polygons_overlap(a["obb_px"], b["obb_px"]):
                    violations.append(
                        f"interior_overlap:{a['role']}({a['label']}) vs {b['role']}({b['label']}) area={aabb_ov:.1f}px2"
                    )

    return {
        "passed": len(violations) == 0,
        "canvas_px": [round(fw, 1), round(fh, 1)],
        "checked_element_count": len(items),
        "violation_count": len(violations),
        "violations": violations[:25],
    }


def _render_kernel_figure(
    df: pd.DataFrame,
    col_labels: dict[str, str],
    col_units: dict[str, str | None],
    role_summary: dict[str, list[str]],
    decision: dict[str, Any],
    out_dir: Path,
    figure_stem: str = "figure_main",
    custom_title: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, str], dict[str, str], list[str], float, str, dict[str, Any]]:
    """Core multi-panel renderer shared identically by primary pipeline and standalone `plot_reproduce.py`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    preset_name = decision.get("journal_preset", "double_col")
    if preset_name not in JOURNAL_PRESETS:
        preset_name = "double_col"
    preset = JOURNAL_PRESETS[preset_name]
    probe_texts = list(col_labels.values()) + [str(custom_title or "")]
    for gc_cand in (role_summary.get("categorical_group_columns") or []):
        if gc_cand in df.columns:
            probe_texts.extend([str(v) for v in df[gc_cand].dropna().unique()[:20]])
    has_cjk_chars = any(
        (0x2E80 <= ord(ch) <= 0x9FFF) or (0xF900 <= ord(ch) <= 0xFAFF) or (0x3000 <= ord(ch) <= 0x303F)
        for txt in probe_texts
        for ch in str(txt)
    )
    font_info, cmap_pts = configure_publication_fonts(preset_name, prefer_cjk=has_cjk_chars)
    alias_reg: dict[str, str] = {}
    used_aliases: set[str] = set()
    plotted_label_lookup: dict[str, str] = {}

    enc = decision["encoding_spec"]
    primary_family = decision.get("statistical_overlay_spec", {}).get("primary_inference_family", "nonparametric_rank_based")
    feat_rank_map = {d["feature"]: d for d in (decision.get("feature_group_effect_ranking") or [])}
    chart_kind = decision["recommended_chart"]
    gcol = enc.get("group")
    ycol = enc.get("y")
    xcol = enc.get("x")
    facets = list(enc.get("facets") or [])
    prog_col = enc.get("progression_x")
    color_col = enc.get("color_by")
    cat_role_cols = set(role_summary.get("categorical_group_columns") or [])

    width_in = preset["width_in"]
    dpi = int(preset["dpi"])
    panels_manifest: list[dict[str, Any]] = []
    used_colors: list[str] = []

    def _lbl(cname: str | None) -> str:
        if not cname:
            return ""
        return col_labels.get(cname, str(cname).replace("_", " ").title())

    def _unit_of(cname: str | None) -> str | None:
        if not cname:
            return None
        return col_units.get(cname)

    group_order: list[str] = []
    cohort_group_totals: dict[str, int] = {}
    if gcol and gcol in df.columns:
        vc = df[gcol].dropna().astype(str).value_counts()
        group_order = sorted([str(k) for k in vc.index])
        cohort_group_totals = {g: int(vc[g]) for g in group_order}
        used_colors = [
            ADAPTED_LUMINANCE_PALETTE[i % len(ADAPTED_LUMINANCE_PALETTE)]
            for i in range(len(group_order))
        ]

    # 1. Single Raincloud Grouped Comparison
    if chart_kind == "raincloud_comparison" and gcol and ycol:
        fig, ax = plt.subplots(1, 1, figsize=(width_in, max(3.35, width_in * 0.62)), dpi=dpi, layout="constrained")
        fig.set_constrained_layout_pads(w_pad=0.06, h_pad=0.06)
        pm = _draw_raincloud_panel(
            ax, df, gcol, ycol, group_order, cohort_group_totals, _lbl(ycol), "(a)", "", 0,
            cmap_pts, alias_reg, used_aliases, plotted_label_lookup,
            primary_family=primary_family,
            precomputed_feature_entry=feat_rank_map.get(ycol),
            compact=False,
            has_shared_legend=False,
        )
        xlab = ax.set_xlabel(_safe_canvas_label(_lbl(gcol), cmap_pts, alias_reg, used_aliases, prefix="GroupCol"))
        xlab.set_gid("panel_0_xlabel")
        panels_manifest.append(pm)
        fig_title = custom_title or f"Distribution & Statistical Comparison of {_lbl(ycol)} by {_lbl(gcol)}"

    # 2. Independent-Axis Small Multiples Grouped Comparison (Bezdek Iris 4-panel in source-defined order)
    elif chart_kind == "small_multiples_grouped_comparison" and gcol:
        feats = [f for f in facets if f in df.columns] or ([ycol] if ycol else [])
        ncols = 2 if len(feats) <= 4 else 3
        nrows = int(math.ceil(len(feats) / ncols))
        fig_h = max(3.8, 2.82 * nrows + 0.65)
        fig, axes = plt.subplots(nrows, ncols, figsize=(width_in, fig_h), dpi=dpi, squeeze=False, layout="constrained")
        fig.set_constrained_layout_pads(w_pad=0.05, h_pad=0.06, wspace=0.05, hspace=0.08)
        for idx_f, feat in enumerate(feats):
            ax = axes[idx_f // ncols][idx_f % ncols]
            pid = f"({chr(ord('a') + idx_f)})"
            pm = _draw_raincloud_panel(
                ax, df, gcol, feat, group_order, cohort_group_totals, _lbl(feat), pid, _lbl(feat), idx_f,
                cmap_pts, alias_reg, used_aliases, plotted_label_lookup,
                primary_family=primary_family,
                precomputed_feature_entry=feat_rank_map.get(feat),
                compact=True,
                has_shared_legend=True,
                col_frac=1.0 / max(1, ncols),
            )
            panels_manifest.append(pm)
        for empty_i in range(len(feats), nrows * ncols):
            axes[empty_i // ncols][empty_i % ncols].set_visible(False)

        handles = []
        safe_legend_groups = [_safe_canvas_label(g, cmap_pts, alias_reg, used_aliases, prefix="Group") for g in group_order]
        short_leg_groups, leg_lookup = _shorten_group_axis_labels(safe_legend_groups, max_horizontal_len=14)
        plotted_label_lookup.update(leg_lookup)
        for gi, (g, sg) in enumerate(zip(group_order, short_leg_groups)):
            c = ADAPTED_LUMINANCE_PALETTE[gi % len(ADAPTED_LUMINANCE_PALETTE)]
            m = MARKER_CYCLE[gi % len(MARKER_CYCLE)]
            lbl_str = f"{sg} [{g}] (n={cohort_group_totals.get(g, 0)})" if sg != g and len(f"{sg} [{g}]") <= 22 else f"{sg} (n={cohort_group_totals.get(g, 0)})"
            handles.append(
                Line2D([0], [0], marker=m, color="none", markerfacecolor=c, markeredgecolor=STROKE_DARK,
                       markersize=5.2, label=lbl_str)
            )
        handles.append(
            Line2D([0], [0], marker="D", color=STROKE_DARK, markerfacecolor="white", markeredgecolor=STROKE_DARK,
                   markersize=4.3, linewidth=0.9, label="Mean ± 95% t-CI")
        )
        fleg = fig.legend(
            handles=handles, loc="outside upper center",
            ncol=min(len(handles), 4), frameon=True, facecolor="#F8FAFC", edgecolor="#CBD5E1",
        )
        _tag_legend_gids(fleg, 0)
        fig_title = custom_title or f"Multi-Feature Independent-Scale Comparison Across {_lbl(gcol)} Groups"

    # 3. High-Dimensional Horizontal Cultivar Dot-and-Interval Profile + Top 3 Raw-Unit Rainclouds (13-feature Wine)
    elif chart_kind == "multiscale_profile_and_rainclouds" and gcol:
        all_cont = [c for c in role_summary["continuous_feature_columns"] if c not in role_summary["ordered_progression_columns"]]
        if not all_cont:
            all_cont = list(role_summary["continuous_feature_columns"])
        ranked_info = decision.get("feature_group_effect_ranking") or []
        ordered_feats = [d["feature"] for d in ranked_info if d["feature"] in all_cont]
        for c in all_cont:
            if c not in ordered_feats:
                ordered_feats.append(c)
        top_raw = [f for f in facets if f in df.columns][:3] or ordered_feats[:3]

        fig_h = max(7.0, 0.25 * len(ordered_feats) + 3.95)
        fig = plt.figure(figsize=(width_in, fig_h), dpi=dpi, layout="constrained")
        fig.set_constrained_layout_pads(w_pad=0.05, h_pad=0.06, wspace=0.05, hspace=0.08)
        gs = GridSpec(2, 3, figure=fig, height_ratios=[max(1.38, 0.112 * len(ordered_feats)), 1.08])

        # Shared cultivar legend OUTSIDE data region at top center!
        shared_handles = []
        for gi, g in enumerate(group_order):
            c = ADAPTED_LUMINANCE_PALETTE[gi % len(ADAPTED_LUMINANCE_PALETTE)]
            m = MARKER_CYCLE[gi % len(MARKER_CYCLE)]
            sg = _safe_canvas_label(g, cmap_pts, alias_reg, used_aliases, prefix="Group")
            shared_handles.append(
                Line2D([0], [0], marker=m, color=c, linestyle="none", markerfacecolor=c,
                       markeredgecolor=STROKE_DARK, markeredgewidth=0.6, markersize=5.2,
                       label=f"{_lbl(gcol)} {sg} (n={cohort_group_totals.get(g, 0)})")
            )
        shared_handles.append(
            Line2D([0], [0], marker="D", color=STROKE_DARK, markerfacecolor="white", markeredgecolor=STROKE_DARK,
                   markersize=4.3, linewidth=0.9, label="Raw-panel Mean ± 95% t-CI")
        )
        fleg = fig.legend(
            handles=shared_handles, loc="outside upper center",
            ncol=min(len(shared_handles), 4), frameon=True, facecolor="#F8FAFC", edgecolor="#CBD5E1",
        )
        _tag_legend_gids(fleg, 0)

        # Panel (a): HORIZONTAL 13-row cultivar dot-and-interval standardized profile (UNCONNECTED estimates!)
        ax_z = fig.add_subplot(gs[0, :])
        _style_scientific_axes(ax_z, grid_axis="x", panel_idx=0)
        ax_z.axvline(0.0, color="#475569", linestyle="--", linewidth=0.95, zorder=1)

        valid_g_mask = df[gcol].notna()
        z_df = pd.DataFrame(index=df.loc[valid_g_mask].index)
        pooled_params: dict[str, dict[str, Any]] = {}
        for feat in ordered_feats:
            s = df.loc[valid_g_mask, feat].astype(float)
            pm_val = float(s.mean()) if s.notna().any() else 0.0
            sd = float(s.std(ddof=1)) if int(s.notna().sum()) >= 2 else None
            std_ok = bool(sd is not None and np.isfinite(sd) and sd > 1e-12)
            denom = float(sd) if std_ok else 1.0  # type: ignore[arg-type]
            z_df[feat] = (s - pm_val) / denom
            pooled_params[feat] = {"pooled_mean": pm_val, "pooled_sd": sd if std_ok else None, "standardization_valid": std_ok}
        z_df[gcol] = df.loc[valid_g_mask, gcol].astype(str)

        m_feats = len(ordered_feats)
        # Plot top-ranked feature at top row (`y = m_feats - 1 - idx`)
        for r_idx in range(m_feats):
            y_row = float(m_feats - 1 - r_idx)
            if r_idx % 2 == 1:
                ax_z.axhspan(y_row - 0.46, y_row + 0.46, facecolor="#F8FAFC", edgecolor="none", zorder=0)

        z_group_records: list[dict[str, Any]] = []
        for gi, g in enumerate(group_order):
            c = ADAPTED_LUMINANCE_PALETTE[gi % len(ADAPTED_LUMINANCE_PALETTE)]
            m = MARKER_CYCLE[gi % len(MARKER_CYCLE)]
            sub_g = z_df.loc[z_df[gcol] == g, ordered_feats]
            feat_z_means: dict[str, float | None] = {}
            feat_z_details: dict[str, dict[str, Any]] = {}
            # Dodge groups vertically within each horizontal feature row without connecting unordered features!
            dodge = (0.5 * (len(group_order) - 1) - gi) * (0.22 if len(group_order) <= 3 else 0.15)

            for r_idx, feat in enumerate(ordered_feats):
                y_pos = float(m_feats - 1 - r_idx) + dodge
                std_ok = bool(pooled_params[feat]["standardization_valid"])
                st = _kernel_series_stats(sub_g[feat].dropna().to_numpy(dtype=float)) if std_ok else {
                    "n": int(sub_g[feat].notna().sum()), "mean": (0.0 if sub_g[feat].notna().any() else None),
                    "sd": None, "ci95_low": None, "ci95_high": None,
                }
                ci_drawn = False
                if st["n"] > 0 and st["mean"] is not None:
                    feat_z_means[feat] = st["mean"]
                    has_ci = bool(std_ok and st["n"] >= 2 and st["ci95_low"] is not None and st["ci95_high"] is not None and (st["ci95_high"] - st["ci95_low"]) > 1e-15)
                    ci_drawn = _draw_horizontal_point_and_ci(
                        ax_z, y_pos, float(st["mean"]), st["ci95_low"], st["ci95_high"],
                        has_valid_ci=has_ci, panel_idx=0, item_slug=f"{_gid_slug(g)}__{_gid_slug(feat)}",
                        marker=m, color=c, edge_color=STROKE_DARK, cap_half_height=0.055, markersize=4.1, zorder=3 + gi,
                    )
                else:
                    feat_z_means[feat] = None

                feat_z_details[feat] = {
                    "n": st["n"],
                    "z_mean": st["mean"],
                    "z_sd": st["sd"],
                    "z_ci95_low": st["ci95_low"] if ci_drawn else None,
                    "z_ci95_high": st["ci95_high"] if ci_drawn else None,
                    "ci_drawn": ci_drawn,
                }

            z_group_records.append({
                "group": g,
                "n": int(len(sub_g)),
                "color_hex": c,
                "marker": m,
                "linestyle": "none",
                "connected_across_features": False,
                "feature_z_means": feat_z_means,
                "feature_z_summaries": feat_z_details,
            })

        raw_names = [
            _safe_canvas_label(_lbl(feat), cmap_pts, alias_reg, used_aliases, prefix="Feat")
            for feat in ordered_feats
        ]
        full_orig_z = [f"{feat} [{_lbl(feat)}]" for feat in ordered_feats]
        short_names, z_lookup = _collision_free_short_labels(raw_names, full_orig_z, max_len=24)
        plotted_label_lookup.update(z_lookup)

        y_positions = [float(m_feats - 1 - i) for i in range(m_feats)]
        yt_labels = []
        for feat, short in zip(ordered_feats, short_names):
            f_entry = feat_rank_map.get(feat, {})
            padj = f_entry.get("parametric_p_holm") if primary_family == "parametric_normal_theory" else f_entry.get("nonparametric_p_holm", f_entry.get("kw_p_holm"))
            stars = p_to_stars(padj)
            yt_labels.append(f"{short} {stars}" if stars != "ns" else short)

        ax_z.set_yticks(y_positions)
        ax_z.set_yticklabels(yt_labels)
        for ti, t_lbl in enumerate(ax_z.get_yticklabels()):
            t_lbl.set_gid(f"panel_0_ytick_{ti}")
        ax_z.set_ylim(-0.62, m_feats - 0.38)
        xlab_z = ax_z.set_xlabel("Pooled-SD Standardized Score Z = (x − μ_pooled) / s_pooled (Mean ± Pointwise 95% t-CI)")
        xlab_z.set_gid("panel_0_xlabel")
        eff_order_lbl = "ANOVA η²" if primary_family == "parametric_normal_theory" else "KW ε²"
        _set_panel_header(
            ax_z, "(a)",
            f"Standardized {len(ordered_feats)}-Feature Cultivar Profile (Ordered by {eff_order_lbl})",
            panel_idx=0, col_frac=0.95,
        )

        panels_manifest.append({
            "panel_id": "(a)",
            "panel_index": 0,
            "panel_type": "standardized_zscore_profile",
            "orientation": "horizontal_dot_and_interval",
            "connected_across_features": False,
            "group_col": gcol,
            "x_col": "z_score",
            "y_col": "all_continuous_features_ranked",
            "features": ordered_feats,
            "pooled_standardization_params": pooled_params,
            "plotted_label_lookup": z_lookup,
            "x_scale": "standardized_z",
            "y_scale": "categorical_ranked_horizontal",
            "xlim": [float(ax_z.get_xlim()[0]), float(ax_z.get_xlim()[1])],
            "ylim": [float(ax_z.get_ylim()[0]), float(ax_z.get_ylim()[1])],
            "zero_baseline_required": False,
            "zero_baseline_satisfied": True,
            "n_plotted": int(valid_g_mask.sum()),
            "n_analyzed": int(valid_g_mask.sum()),
            "group_summaries": z_group_records,
            "colorbar": {"present": False},
        })

        for idx_r, feat in enumerate(top_raw):
            ax_r = fig.add_subplot(gs[1, idx_r])
            pid = f"({chr(ord('b') + idx_r)})"
            pm = _draw_raincloud_panel(
                ax_r, df, gcol, feat, group_order, cohort_group_totals, _lbl(feat), pid, _lbl(feat), idx_r + 1,
                cmap_pts, alias_reg, used_aliases, plotted_label_lookup,
                primary_family=primary_family,
                precomputed_feature_entry=feat_rank_map.get(feat),
                compact=True,
                has_shared_legend=True,
                col_frac=0.32,
            )
            panels_manifest.append(pm)

        fig_title = custom_title or f"Horizontal {len(ordered_feats)}-Feature Standardized Cultivar Profile & Raw-Unit Distributions"

    # 4. 4-Panel Multivariate Regression & Unconnected Cross-Sectional Stratum Diagnostics (1,030-row Concrete)
    elif chart_kind == "multivariate_regression_diagnostics" and ycol:
        used_colors = ADAPTED_LUMINANCE_PALETTE[:3]
        fig = plt.figure(figsize=(width_in, 6.75), dpi=dpi, layout="constrained")
        fig.set_constrained_layout_pads(w_pad=0.05, h_pad=0.06, wspace=0.05, hspace=0.08)
        gs = GridSpec(2, 2, figure=fig)

        # Panel (a): Primary predictor x vs target y + OLS + 95% conditional-mean CI band
        ax_a = fig.add_subplot(gs[0, 0])
        _style_scientific_axes(ax_a, grid_axis="both", panel_idx=0)
        cb_info: dict[str, Any] = {"present": False}
        cat_scatter_map: list[dict[str, Any]] = []

        use_num_cbar = False
        use_cat_color = False
        if color_col and color_col in df.columns and color_col not in (xcol, ycol):
            is_semantic_cat = (
                color_col in cat_role_cols
                or pd.api.types.is_object_dtype(df[color_col])
                or pd.api.types.is_string_dtype(df[color_col])
                or pd.api.types.is_bool_dtype(df[color_col])
            )
            joint_n = int(df[[xcol, ycol, color_col]].dropna().shape[0])
            if is_semantic_cat and 2 <= int(df[color_col].nunique(dropna=True)) <= 8 and joint_n >= 3:
                use_cat_color = True
            elif not is_semantic_cat and pd.api.types.is_numeric_dtype(df[color_col]) and joint_n >= 3:
                use_num_cbar = True

        cols_a = [xcol, ycol, color_col] if (use_num_cbar or use_cat_color) else [xcol, ycol]
        sub_a = df[cols_a].dropna()
        xv = sub_a[xcol].to_numpy(dtype=float)
        yv = sub_a[ycol].to_numpy(dtype=float)

        if use_num_cbar and xv.size > 0:
            cv = sub_a[color_col].to_numpy(dtype=float)
            vmin_c, vmax_c = float(np.min(cv)), float(np.max(cv))
            sc = ax_a.scatter(
                xv, yv, c=cv, cmap="cividis", vmin=vmin_c, vmax=vmax_c,
                s=12.0 if len(sub_a) <= 600 else 8.5, alpha=0.80, edgecolors="none", zorder=2,
            )
            sc.set_gid("panel_0_scatter_continuous")
            cbar = fig.colorbar(sc, ax=ax_a, pad=0.02, aspect=22)
            cb_lbl = _safe_canvas_label(_lbl(color_col), cmap_pts, alias_reg, used_aliases, prefix="ColorVar")
            cbar.set_label(cb_lbl, fontsize=max(7.0, preset["base_pt"] - 0.8))
            cbar.ax.tick_params(labelsize=7.0)
            cb_info = {"present": True, "column": color_col, "label": _lbl(color_col), "cmap": "cividis", "vmin": vmin_c, "vmax": vmax_c}
        elif use_cat_color and xv.size > 0:
            cats_a = sorted([str(k) for k in sub_a[color_col].astype(str).unique()])
            used_colors = [ADAPTED_LUMINANCE_PALETTE[i % len(ADAPTED_LUMINANCE_PALETTE)] for i in range(len(cats_a))]
            for ci_i, cg in enumerate(cats_a):
                m_cg = (sub_a[color_col].astype(str) == cg).to_numpy()
                scg = _safe_canvas_label(cg, cmap_pts, alias_reg, used_aliases, prefix="Grp")
                mk_c = MARKER_CYCLE[ci_i % len(MARKER_CYCLE)]
                sc_c = ax_a.scatter(
                    xv[m_cg], yv[m_cg], c=used_colors[ci_i], marker=mk_c,
                    s=13.5, alpha=0.78, edgecolors=STROKE_DARK, linewidths=0.35, label=f"{scg} (n={int(m_cg.sum())})", zorder=2,
                )
                sc_c.set_gid(f"panel_0_series_{_gid_slug(cg)}")
                cat_scatter_map.append({"group": cg, "n": int(m_cg.sum()), "color_hex": used_colors[ci_i], "marker": mk_c})
            leg_a = ax_a.legend(loc="lower right", frameon=True, facecolor="#FFFFFFEE", edgecolor="#CBD5E1", fontsize=7.0)
            _tag_legend_gids(leg_a, 1)
        elif xv.size > 0:
            sc_u = ax_a.scatter(
                xv, yv, c=ADAPTED_LUMINANCE_PALETTE[0], s=12.0, alpha=0.72,
                edgecolors=STROKE_DARK, linewidths=0.3, zorder=2,
            )
            sc_u.set_gid("panel_0_scatter_uniform")

        r_p, p_p = (stats.pearsonr(xv, yv) if xv.size >= 3 and np.std(xv) > 0 and np.std(yv) > 0 else (0.0, 1.0))
        r_s, p_s = (stats.spearmanr(xv, yv) if xv.size >= 3 and np.std(xv) > 0 and np.std(yv) > 0 else (0.0, 1.0))
        ols_drawn = False
        ols_slope: float | None = None
        ols_intercept: float | None = None
        if xv.size >= 4 and np.std(xv) > 0:
            lr = stats.linregress(xv, yv)
            ols_slope = float(lr.slope)
            ols_intercept = float(lr.intercept)
            xs = np.linspace(float(np.min(xv)), float(np.max(xv)), 100)
            ys_hat = lr.intercept + lr.slope * xs
            resid = yv - (lr.intercept + lr.slope * xv)
            s_err = math.sqrt(float(np.sum(resid**2)) / max(1, xv.size - 2))
            x_bar = float(np.mean(xv))
            sxx = float(np.sum((xv - x_bar) ** 2))
            t_val = float(stats.t.ppf(0.975, df=max(1, xv.size - 2)))
            ci_band = t_val * s_err * np.sqrt(1.0 / xv.size + ((xs - x_bar) ** 2) / max(1e-12, sxx))
            ols_line, = ax_a.plot(xs, ys_hat, color="#B34700", linewidth=1.6, zorder=4)
            ols_line.set_gid("panel_0_ols_line")
            ols_poly = ax_a.fill_between(xs, ys_hat - ci_band, ys_hat + ci_band, color="#B34700", alpha=0.22, zorder=3)
            ols_poly.set_gid("panel_0_ols_ci_band")
            ols_drawn = True

        ax_a.set_xlabel(_safe_canvas_label(_lbl(xcol), cmap_pts, alias_reg, used_aliases, prefix="X")).set_gid("panel_0_xlabel")
        ax_a.set_ylabel(_safe_canvas_label(_lbl(ycol), cmap_pts, alias_reg, used_aliases, prefix="Y")).set_gid("panel_0_ylabel")
        stat_sub_a = f"N={xv.size}, r={float(r_p):.3f} ({format_p_value(float(p_p))}), ρ={float(r_s):.3f}, R²={float(r_p)**2:.3f}"
        _set_panel_header(ax_a, "(a)", "Bivariate Fit & 95% Band", subtitle_stat=stat_sub_a, panel_idx=0, col_frac=0.45)
        panels_manifest.append({
            "panel_id": "(a)",
            "panel_index": 0,
            "panel_type": "bivariate_ols_scatter",
            "x_col": xcol,
            "y_col": ycol,
            "color_col_used": color_col if (use_num_cbar or use_cat_color) else None,
            "color_encoding_mode": "continuous_colorbar" if use_num_cbar else ("categorical_palette" if use_cat_color else "uniform"),
            "categorical_legend_entries": cat_scatter_map,
            "group_summaries": cat_scatter_map if use_cat_color else [],
            "x_label": _lbl(xcol),
            "y_label": _lbl(ycol),
            "x_scale": "linear",
            "y_scale": "linear",
            "xlim": [float(ax_a.get_xlim()[0]), float(ax_a.get_xlim()[1])],
            "ylim": [float(ax_a.get_ylim()[0]), float(ax_a.get_ylim()[1])],
            "zero_baseline_required": False,
            "zero_baseline_satisfied": True,
            "ols_band_drawn": ols_drawn,
            "ols_slope": ols_slope,
            "ols_intercept": ols_intercept,
            "n_plotted": int(xv.size),
            "n_analyzed": int(xv.size),
            "x_summary": _kernel_series_stats(xv),
            "y_summary": _kernel_series_stats(yv),
            "statistical_tests": {
                "pearson_r": float(r_p),
                "pearson_p": float(p_p),
                "r_squared": float(r_p) ** 2,
                "spearman_rho": float(r_s),
                "spearman_p": float(p_s),
            },
            "colorbar": cb_info,
        })

        # Panel (b): UNCONNECTED Cross-Sectional Stratum Summary (zero lines/ribbons interpolating across cohorts!)
        ax_b = fig.add_subplot(gs[0, 1])
        _style_scientific_axes(ax_b, grid_axis="y", panel_idx=1)
        ranked_preds = [d["feature"] for d in (decision.get("target_predictor_ranking") or [])]
        other_cont_b = [c for c in role_summary["continuous_feature_columns"] if c not in (xcol, ycol)]
        b_xcol = prog_col if (prog_col and prog_col in df.columns and prog_col != ycol) else next(
            (c for c in ranked_preds if c != xcol and c in df.columns),
            (other_cont_b[0] if other_cont_b else xcol),
        )
        sub_b = df[[b_xcol, ycol]].dropna()
        bx = sub_b[b_xcol].to_numpy(dtype=float)
        by = sub_b[ycol].to_numpy(dtype=float)
        stratum_nodes: list[dict[str, Any]] = []
        singleton_node_count = 0
        rng_b = np.random.default_rng(1030)
        b_mode = "discrete_ordered_strata"

        if bx.size == 0:
            ax_b.text(0.5, 0.5, "Insufficient joint observations", transform=ax_b.transAxes, ha="center", va="center")
            rb_s, pb_s = 0.0, 1.0
        else:
            u_bx = np.sort(np.unique(bx))
            if 3 <= u_bx.size <= 22:
                # Distinct ordered cross-sectional positions 0..K-1 with raw day + exact n labels and NO connecting lines!
                pos_ticks: list[float] = []
                tick_lbls_b: list[str] = []
                b_unit_short = "d" if (_unit_of(b_xcol) and "day" in str(_unit_of(b_xcol)).lower()) else ""
                for pos_i, ux in enumerate(u_bx):
                    sy = by[bx == ux]
                    if sy.size == 0:
                        continue
                    st_s = _kernel_series_stats(sy)
                    raw_val_str = f"{int(ux)}" if float(ux).is_integer() else f"{ux:g}"
                    slug_b = f"age_{_gid_slug(raw_val_str)}"
                    jit_b = rng_b.uniform(-0.22, 0.22, size=sy.size) if sy.size > 1 else np.array([0.0])
                    ax_b.scatter(
                        np.full(sy.size, float(pos_i)) + jit_b, sy,
                        s=7.5, c="#94A3B8", alpha=0.38, edgecolors="none", zorder=1,
                    )
                    # Subtle median horizontal tick for n>=3
                    if st_s["n"] >= 3 and st_s["median"] is not None:
                        med_l, = ax_b.plot(
                            [pos_i - 0.20, pos_i + 0.20], [float(st_s["median"]), float(st_s["median"])],
                            color="#B34700", linewidth=1.3, zorder=3,
                        )
                        med_l.set_gid(f"panel_1_median_{slug_b}")
                    ci_drawn_b = _draw_vertical_point_and_ci(
                        ax_b, float(pos_i), float(st_s["mean"]), st_s["ci95_low"], st_s["ci95_high"], st_s["n"],
                        panel_idx=1, item_slug=slug_b, marker="o", face_color="#0A2642", edge_color="#0A2642",
                        cap_half_width=0.14, zorder=5,
                    )
                    if not ci_drawn_b:
                        singleton_node_count += 1
                    pos_ticks.append(float(pos_i))
                    if len(u_bx) <= 7:
                        tick_lbls_b.append(f"{raw_val_str}{b_unit_short}\n(n={st_s['n']})")
                    else:
                        tick_lbls_b.append(f"{raw_val_str}{b_unit_short} (n={st_s['n']})")
                    stratum_nodes.append({
                        "position_index": pos_i,
                        "x_value": float(ux),
                        "raw_label": raw_val_str,
                        "n": st_s["n"],
                        "mean": st_s["mean"],
                        "sd": st_s["sd"],
                        "ci95_low": st_s["ci95_low"] if ci_drawn_b else None,
                        "ci95_high": st_s["ci95_high"] if ci_drawn_b else None,
                        "ci_drawn": ci_drawn_b,
                        "median": st_s["median"],
                        "q1": st_s["q1"],
                        "q3": st_s["q3"],
                    })
                ax_b.set_xticks(pos_ticks)
                if len(u_bx) > 7:
                    ax_b.set_xticklabels(tick_lbls_b, rotation=90, ha="center", va="top", fontsize=7.0)
                else:
                    ax_b.set_xticklabels(tick_lbls_b, fontsize=7.0)
                for ti, t_lbl in enumerate(ax_b.get_xticklabels()):
                    t_lbl.set_gid(f"panel_1_xtick_{ti}")
                ax_b.set_xlim(-0.60, len(pos_ticks) - 0.40)

                b_hi_vals = [float(np.max(by))] + [float(nd["ci95_high"]) for nd in stratum_nodes if nd.get("ci95_high") is not None]
                b_lo_vals = [float(np.min(by))] + [float(nd["ci95_low"]) for nd in stratum_nodes if nd.get("ci95_low") is not None]
                b_min_v, b_max_v = min(b_lo_vals), max(b_hi_vals)
                b_span_v = max(1.0, b_max_v - b_min_v)
                ax_b.set_ylim(b_min_v - 0.06 * b_span_v, b_max_v + 0.34 * b_span_v)

                leg_b_handles = [
                    Line2D([0], [0], marker="o", color="#0A2642", linestyle="none", markersize=4.1, label="Mean ± 95% CI"),
                    Line2D([0], [0], color="#B34700", linewidth=1.3, label="Median"),
                ]
                if singleton_node_count > 0:
                    leg_b_handles.append(
                        Line2D([0], [0], marker="o", color="none", markerfacecolor="white", markeredgecolor="#B34700",
                               markeredgewidth=1.1, markersize=4.1, label="Singleton (n=1)")
                    )
                rb_s, pb_s = (stats.spearmanr(bx, by) if bx.size >= 3 and np.std(bx) > 0 and np.std(by) > 0 else (0.0, 1.0))
                leg_b = ax_b.legend(
                    handles=leg_b_handles, loc="upper left", ncol=2 if singleton_node_count > 0 else 2,
                    frameon=True, facecolor="#FFFFFFF2", edgecolor="#CBD5E1", fontsize=7.0,
                    columnspacing=0.8, handletextpad=0.4, borderpad=0.3,
                )
                _tag_legend_gids(leg_b, 2)
            else:
                b_mode = "quantile_binned_strata_unconnected"
                ax_b.scatter(bx, by, s=9.5, c="#94A3B8", alpha=0.45, edgecolors="none", zorder=1)
                q_edges = np.unique(np.percentile(bx, np.linspace(0, 100, 9)))
                if q_edges.size >= 3:
                    span_bx = max(1e-9, float(np.max(bx) - np.min(bx)))
                    for bi in range(len(q_edges) - 1):
                        mask = (bx >= q_edges[bi]) & (bx <= q_edges[bi + 1] if bi == len(q_edges) - 2 else bx < q_edges[bi + 1])
                        if int(np.sum(mask)) >= 2:
                            st_q = _kernel_series_stats(by[mask])
                            xm = float(np.median(bx[mask]))
                            ci_ok = _draw_vertical_point_and_ci(
                                ax_b, xm, float(st_q["mean"]), st_q["ci95_low"], st_q["ci95_high"], st_q["n"],
                                panel_idx=1, item_slug=f"bin_{bi}", marker="o", face_color="#0A2642", edge_color="#0A2642",
                                cap_half_width=0.015 * span_bx, zorder=4,
                            )
                            stratum_nodes.append({
                                "position_index": bi,
                                "x_value": xm,
                                "n": st_q["n"],
                                "mean": st_q["mean"],
                                "ci95_low": st_q["ci95_low"] if ci_ok else None,
                                "ci95_high": st_q["ci95_high"] if ci_ok else None,
                                "ci_drawn": ci_ok,
                                "median": st_q["median"],
                            })
                rb_s, pb_s = (stats.spearmanr(bx, by) if bx.size >= 3 and np.std(bx) > 0 and np.std(by) > 0 else (0.0, 1.0))

        b_spacing_note = " (ordered strata)" if b_mode == "discrete_ordered_strata" else ""
        ax_b.set_xlabel(_safe_canvas_label(_lbl(b_xcol) + b_spacing_note, cmap_pts, alias_reg, used_aliases, prefix="ProgX")).set_gid("panel_1_xlabel")
        ax_b.set_ylabel(_safe_canvas_label(_lbl(ycol), cmap_pts, alias_reg, used_aliases, prefix="Y")).set_gid("panel_1_ylabel")
        stat_sub_b = f"N={bx.size}, Spearman ρ={float(rb_s):.3f} ({format_p_value(float(pb_s))})"
        _set_panel_header(ax_b, "(b)", "Cross-Sectional Strata", subtitle_stat=stat_sub_b, panel_idx=1, col_frac=0.48)
        panels_manifest.append({
            "panel_id": "(b)",
            "panel_index": 1,
            "panel_type": "cross_sectional_stratum_points",
            "summary_design": "cross_sectional_strata_unconnected",
            "interpolating_lines_drawn": False,
            "interpolating_ribbons_drawn": False,
            "x_col": b_xcol,
            "y_col": ycol,
            "x_label": _lbl(b_xcol),
            "y_label": _lbl(ycol),
            "x_scale": b_mode,
            "y_scale": "linear",
            "xlim": [float(ax_b.get_xlim()[0]), float(ax_b.get_xlim()[1])],
            "ylim": [float(ax_b.get_ylim()[0]), float(ax_b.get_ylim()[1])],
            "zero_baseline_required": False,
            "zero_baseline_satisfied": True,
            "singleton_nodes_without_ci": singleton_node_count,
            "stratum_node_summaries": stratum_nodes,
            "n_plotted": int(bx.size),
            "n_analyzed": int(bx.size),
            "x_summary": _kernel_series_stats(bx),
            "y_summary": _kernel_series_stats(by),
            "statistical_tests": {"spearman_rho": float(rb_s), "spearman_p": float(pb_s)},
            "colorbar": {"present": False},
        })

        # Panel (c): Target distribution diagnostic (zero-baseline density histogram + KDE + explicit inverse unit e.g. MPa⁻¹)
        ax_c = fig.add_subplot(gs[1, 0])
        _style_scientific_axes(ax_c, grid_axis="y", panel_idx=2)
        y_all = df[ycol].dropna().to_numpy(dtype=float)
        y_all = y_all[np.isfinite(y_all)]
        yst = _kernel_series_stats(y_all)
        y_unit_raw = _unit_of(ycol)
        dens_unit = f"{y_unit_raw}⁻¹" if y_unit_raw else None
        dens_ylabel = f"Probability Density ({dens_unit})" if dens_unit else "Probability Density"
        hist_bin_cnt = 0
        density_integral = 0.0
        if y_all.size > 0:
            dens_vals, bin_edges, _ = ax_c.hist(
                y_all, bins="auto", density=True, color="#47B0E0", alpha=0.55, edgecolor="#0A2642", linewidth=0.6, zorder=2
            )
            hist_bin_cnt = int(len(dens_vals))
            density_integral = round(float(np.sum(dens_vals * np.diff(bin_edges))), 5)
            if y_all.size >= 8 and yst["sd"] is not None and yst["sd"] > 0:
                kde_y = stats.gaussian_kde(y_all)
                yg = np.linspace(yst["min"], yst["max"], 140)
                ax_c.plot(yg, kde_y(yg), color="#0A2642", linewidth=1.5, zorder=3, label="KDE")
            ax_c.axvline(yst["mean"], color="#B34700", linestyle="-", linewidth=1.3, zorder=4, label=f"Mean ({yst['mean']:.2f})")
            ax_c.axvline(yst["median"], color="#0A2642", linestyle="--", linewidth=1.3, zorder=4, label=f"Median ({yst['median']:.2f})")
            ax_c.set_ylim(0.0, ax_c.get_ylim()[1] * 1.32)
            leg_c = ax_c.legend(
                loc="upper right", frameon=True, facecolor="#FFFFFFF2", edgecolor="#CBD5E1",
                fontsize=7.0, borderpad=0.3, handletextpad=0.4,
            )
            _tag_legend_gids(leg_c, 3)
        ax_c.set_xlabel(_safe_canvas_label(_lbl(ycol), cmap_pts, alias_reg, used_aliases, prefix="Target")).set_gid("panel_2_xlabel")
        ax_c.set_ylabel(_safe_canvas_label(dens_ylabel, cmap_pts, alias_reg, used_aliases, prefix="DensY")).set_gid("panel_2_ylabel")
        shap_txt = f", Shapiro p={yst['shapiro_p']:.2e}" if yst.get("shapiro_p") is not None else ""
        _set_panel_header(
            ax_c, "(c)", "Response Density",
            subtitle_stat=f"N={y_all.size}, SD={yst['sd']:.2f}{shap_txt}" if yst.get("sd") else f"N={y_all.size}",
            panel_idx=2, col_frac=0.48,
        )
        panels_manifest.append({
            "panel_id": "(c)",
            "panel_index": 2,
            "panel_type": "target_distribution_diagnostic",
            "x_col": ycol,
            "y_col": ycol,
            "y_label": _lbl(ycol),
            "y_unit": y_unit_raw,
            "density_unit": dens_unit,
            "x_scale": "linear",
            "y_scale": "linear_density",
            "xlim": [float(ax_c.get_xlim()[0]), float(ax_c.get_xlim()[1])],
            "ylim": [float(ax_c.get_ylim()[0]), float(ax_c.get_ylim()[1])],
            "zero_baseline_required": True,
            "zero_baseline_satisfied": bool(abs(ax_c.get_ylim()[0]) <= 1e-9),
            "hist_bin_count": hist_bin_cnt,
            "hist_density_integral": density_integral,
            "n_plotted": int(y_all.size),
            "n_analyzed": int(y_all.size),
            "y_summary": yst,
            "colorbar": {"present": False},
        })

        # Panel (d): Unadjusted marginal correlation forest plot with EXPLICIT paired n per predictor!
        ax_d = fig.add_subplot(gs[1, 1])
        _style_scientific_axes(ax_d, grid_axis="x", panel_idx=3)
        all_preds_info = [d for d in (decision.get("target_predictor_ranking") or []) if d.get("available", True)]
        total_tested_preds = len(all_preds_info)
        preds_info = list(all_preds_info[:12])
        preds_info.reverse()
        ax_d.axvline(0.0, color="#334155", linestyle="--", linewidth=0.9, zorder=1)
        y_pos = np.arange(len(preds_info), dtype=float)

        forest_records = []
        raw_names_d = []
        orig_names_d = []
        paired_ns_d = []
        stars_d = []
        for idx_p, pinfo in enumerate(preds_info):
            f_name = pinfo["feature"]
            f_slug = _gid_slug(f_name)
            rho = float(pinfo["spearman_rho"])
            pr = float(pinfo["pearson_r"])
            np_i = int(pinfo["n"])
            padj_s = float(pinfo["spearman_p_holm"]) if pinfo.get("spearman_p_holm") is not None else float(pinfo["spearman_p"])
            padj_p = float(pinfo["pearson_p_holm"]) if pinfo.get("pearson_p_holm") is not None else float(pinfo["pearson_p"])
            ci_s = bonett_wright_spearman_ci(rho, np_i)
            ci_p = fisher_z_ci(pr, np_i)

            _draw_horizontal_point_and_ci(
                ax_d, float(idx_p) + 0.14, rho, ci_s[0] if ci_s else None, ci_s[1] if ci_s else None,
                has_valid_ci=(ci_s is not None), panel_idx=3, item_slug=f"spearman__{f_slug}",
                marker="o", color="#0A2642", edge_color=STROKE_DARK, cap_half_height=0.07, markersize=3.8, zorder=3,
            )
            _draw_horizontal_point_and_ci(
                ax_d, float(idx_p) - 0.14, pr, ci_p[0] if ci_p else None, ci_p[1] if ci_p else None,
                has_valid_ci=(ci_p is not None), panel_idx=3, item_slug=f"pearson__{f_slug}",
                marker="s", color="#B34700", edge_color=STROKE_DARK, cap_half_height=0.07, markersize=3.6, zorder=3,
            )
            forest_records.append({
                "feature": f_name,
                "row_index": idx_p,
                "n": np_i,
                "association_scope": "unadjusted_marginal_bivariate",
                "spearman_rho": rho,
                "spearman_ci95": [ci_s[0], ci_s[1]] if ci_s else None,
                "spearman_p_holm": padj_s,
                "pearson_r": pr,
                "pearson_ci95": [ci_p[0], ci_p[1]] if ci_p else None,
                "pearson_p_holm": padj_p,
                "p_holm_adjusted": padj_s,
                "holm_family_size": total_tested_preds,
            })
            nm = _safe_canvas_label(re.sub(r"\s*\([^\)]*\)\s*$", "", _lbl(f_name)), cmap_pts, alias_reg, used_aliases, prefix="Pred")
            raw_names_d.append(nm)
            orig_names_d.append(f"{f_name} [{_lbl(f_name)}]")
            paired_ns_d.append(np_i)
            stars_d.append(p_to_stars(padj_s))

        short_d, d_lookup = _collision_free_short_labels(raw_names_d, orig_names_d, max_len=12)
        yd_labels = []
        for nm, orig_full, np_i, st_s in zip(short_d, orig_names_d, paired_ns_d, stars_d):
            lbl_n = f"{nm} (n={np_i}) {st_s}" if st_s != "ns" else f"{nm} (n={np_i})"
            yd_labels.append(lbl_n)
            d_lookup[lbl_n] = orig_full
        plotted_label_lookup.update(d_lookup)

        ax_d.set_yticks(y_pos)
        ax_d.set_yticklabels(yd_labels, fontsize=7.0)
        for ti, t_lbl in enumerate(ax_d.get_yticklabels()):
            t_lbl.set_gid(f"panel_3_ytick_{ti}")
        ax_d.set_xlim(-1.05, 1.05)
        if len(preds_info) > 0:
            ax_d.set_ylim(-2.55, len(preds_info) - 0.10)
            leg_d_handles = [
                Line2D([0], [0], marker="o", color="#0A2642", markersize=3.8, linewidth=1.0, label="Spearman ρ ± 95% CI"),
                Line2D([0], [0], marker="s", color="#B34700", markersize=3.6, linewidth=1.0, label="Pearson r ± 95% CI"),
            ]
            leg_d = ax_d.legend(
                handles=leg_d_handles, loc="lower center", frameon=True,
                facecolor="#FFFFFFF2", edgecolor="#CBD5E1", fontsize=7.0, borderpad=0.3,
            )
            _tag_legend_gids(leg_d, 4)

        min_pn = min(paired_ns_d) if paired_ns_d else 0
        max_pn = max(paired_ns_d) if paired_ns_d else 0
        n_stat_d = f"Paired n={min_pn}" if min_pn == max_pn else f"Paired n={min_pn}..{max_pn}"
        ax_d.set_xlabel("Marginal Correlation (± 95% CI)").set_gid("panel_3_xlabel")
        _set_panel_header(ax_d, "(d)", "Marginal Associations", subtitle_stat=f"{n_stat_d}, Holm m={total_tested_preds}", panel_idx=3, col_frac=0.48)
        panels_manifest.append({
            "panel_id": "(d)",
            "panel_index": 3,
            "panel_type": "predictor_association_forest",
            "association_scope": "unadjusted_marginal_bivariate",
            "target_col": ycol,
            "total_tested_predictors": total_tested_preds,
            "displayed_predictor_count": len(forest_records),
            "paired_n_min": min_pn,
            "paired_n_max": max_pn,
            "per_predictor_paired_n": {r["feature"]: r["n"] for r in forest_records},
            "plotted_label_lookup": d_lookup,
            "x_scale": "correlation_minus1_to_1",
            "y_scale": "ranked_predictors",
            "xlim": [float(ax_d.get_xlim()[0]), float(ax_d.get_xlim()[1])],
            "ylim": [float(ax_d.get_ylim()[0]), float(ax_d.get_ylim()[1])],
            "zero_baseline_required": False,
            "zero_baseline_satisfied": True,
            "n_plotted": max_pn,
            "n_analyzed": max_pn,
            "predictors": forest_records,
            "colorbar": {"present": False},
        })
        fig_title = custom_title or f"Multivariate Regression, Cross-Sectional Strata & Marginal Effects for {_lbl(ycol)}"

    # 4b. Dedicated Adjusted Multivariable HC3 Coefficient View (`multivariable_adjusted_hc3_forest`)
    elif chart_kind == "multivariable_adjusted_hc3_forest" and ycol:
        used_colors = [ADAPTED_LUMINANCE_PALETTE[0], ADAPTED_LUMINANCE_PALETTE[1]]
        ols_diag = decision.get("multivariable_ols_diagnostics") or {}
        fit = ols_diag.get("fit") or {}
        slope_terms = [t for t in (fit.get("coefficients") or []) if t.get("term") != "(Intercept)"]
        slope_terms.sort(key=lambda t: abs(float(t.get("standardized_beta") or 0.0)))

        fig_h = max(3.6, 0.36 * len(slope_terms) + 1.2)
        fig, ax = plt.subplots(1, 1, figsize=(width_in, fig_h), dpi=dpi, layout="constrained")
        fig.set_constrained_layout_pads(w_pad=0.06, h_pad=0.06)
        _style_scientific_axes(ax, grid_axis="x", panel_idx=0)
        ax.axvline(0.0, color="#334155", linestyle="--", linewidth=0.95, zorder=1)

        adj_records = []
        y_labels_adj = []
        for idx_t, term in enumerate(slope_terms):
            fcol = term["term"]
            std_b = term.get("standardized_beta")
            std_ci = term.get("standardized_ci95_hc3")
            p_hc3 = term.get("p_hc3")
            ci_ok = False
            if std_b is not None:
                ci_ok = _draw_horizontal_point_and_ci(
                    ax, float(idx_t), float(std_b),
                    std_ci[0] if std_ci else None, std_ci[1] if std_ci else None,
                    has_valid_ci=bool(term.get("inference_available") and std_ci is not None),
                    panel_idx=0, item_slug=f"hc3__{_gid_slug(fcol)}",
                    marker="o" if (std_b >= 0) else "s",
                    color="#0A2642" if (std_b >= 0) else "#B34700",
                    edge_color=STROKE_DARK, cap_half_height=0.09, markersize=4.4, zorder=4,
                )
            nm = _safe_canvas_label(_lbl(fcol), cmap_pts, alias_reg, used_aliases, prefix="AdjPred")
            st_s = p_to_stars(p_hc3)
            y_labels_adj.append(f"{nm} {st_s}" if st_s != "ns" else nm)
            adj_records.append({
                "feature": fcol,
                "standardized_beta": std_b,
                "standardized_ci95_hc3": std_ci if ci_ok else None,
                "coef_beta_raw": term.get("coef_beta"),
                "se_hc3_robust": term.get("se_hc3_robust"),
                "p_hc3": p_hc3,
                "inference_available": bool(term.get("inference_available")),
            })

        ax.set_yticks(np.arange(len(slope_terms), dtype=float))
        ax.set_yticklabels(y_labels_adj)
        for ti, t_lbl in enumerate(ax.get_yticklabels()):
            t_lbl.set_gid(f"panel_0_ytick_{ti}")
        ax.set_xlabel("Adjusted Standardized Regression Coefficient β_std (± 95% HC3 Robust CI)").set_gid("panel_0_xlabel")
        n_comp = int(fit.get("n_complete", 0))
        r2_v = fit.get("r_squared", 0.0)
        _set_panel_header(
            ax, "(a)", f"Adjusted Multivariable OLS Effects on {_lbl(ycol)}",
            subtitle_stat=f"Complete-case N={n_comp}, R²={r2_v:.4f} (adj R²={fit.get('adj_r_squared', 0.0):.4f}), HC3 robust inference",
            panel_idx=0,
        )
        panels_manifest.append({
            "panel_id": "(a)",
            "panel_index": 0,
            "panel_type": "adjusted_hc3_coefficient_forest",
            "association_scope": "multivariable_adjusted_ols_hc3",
            "target_col": ycol,
            "x_scale": "standardized_beta_sd_units",
            "y_scale": "ranked_adjusted_predictors",
            "xlim": [float(ax.get_xlim()[0]), float(ax.get_xlim()[1])],
            "ylim": [float(ax.get_ylim()[0]), float(ax.get_ylim()[1])],
            "zero_baseline_required": False,
            "zero_baseline_satisfied": True,
            "n_plotted": n_comp,
            "n_analyzed": n_comp,
            "r_squared": r2_v,
            "adjusted_terms": adj_records,
            "colorbar": {"present": False},
        })
        fig_title = custom_title or f"Adjusted Multivariable HC3 Regression Coefficients for {_lbl(ycol)}"

    # 5. Cleveland Dot-and-Interval Plot (>8 categories)
    elif chart_kind == "cleveland_dot_comparison" and gcol and ycol:
        sub = df[[gcol, ycol]].dropna()
        sub_g = sub[gcol].astype(str)
        cats = [str(k) for k in sub_g.unique()]
        summaries = []
        for c_name in cats:
            vals = sub.loc[sub_g == c_name, ycol].to_numpy(dtype=float)
            vals = vals[np.isfinite(vals)]
            if vals.size == 0:
                continue
            st = _kernel_series_stats(vals)
            st["group"] = c_name
            st["color_hex"] = ADAPTED_LUMINANCE_PALETTE[0]
            st["marker"] = "o"
            st["linestyle"] = "none"
            summaries.append(st)
        summaries.sort(key=lambda d: d["mean"] if d["mean"] is not None else -np.inf)
        used_colors = [ADAPTED_LUMINANCE_PALETTE[0], ADAPTED_LUMINANCE_PALETTE[1]]

        fig_h = max(3.3, 0.28 * len(summaries) + 1.05)
        fig, ax = plt.subplots(1, 1, figsize=(width_in, fig_h), dpi=dpi, layout="constrained")
        fig.set_constrained_layout_pads(w_pad=0.06, h_pad=0.06)
        _style_scientific_axes(ax, grid_axis="both", panel_idx=0)
        y_idx = np.arange(len(summaries), dtype=float)
        for yi, s in enumerate(summaries):
            has_ci = bool(s["n"] >= 2 and s["ci95_low"] is not None and s["ci95_high"] is not None and (s["ci95_high"] - s["ci95_low"]) > 1e-15)
            s["ci_drawn"] = _draw_horizontal_point_and_ci(
                ax, float(yi), float(s["mean"]), s["ci95_low"], s["ci95_high"],
                has_valid_ci=has_ci, panel_idx=0, item_slug=_gid_slug(s["group"]),
                marker="o", color=ADAPTED_LUMINANCE_PALETTE[0], edge_color=STROKE_DARK, cap_half_height=0.10, markersize=4.4, zorder=4,
            )
        meds = [s["median"] for s in summaries]
        sc_m = ax.scatter(meds, y_idx, marker="D", s=17, facecolors="white", edgecolors=ADAPTED_LUMINANCE_PALETTE[1], linewidths=1.0, label="Median", zorder=5)
        sc_m.set_gid("panel_0_medians")
        ax.set_yticks(y_idx)
        ax.set_yticklabels([
            f"{_safe_canvas_label(s['group'], cmap_pts, alias_reg, used_aliases, prefix='Cat')} (n={s['n']})"
            for s in summaries
        ])
        for ti, t_lbl in enumerate(ax.get_yticklabels()):
            t_lbl.set_gid(f"panel_0_ytick_{ti}")
        ax.set_xlabel(_safe_canvas_label(_lbl(ycol), cmap_pts, alias_reg, used_aliases, prefix="Y")).set_gid("panel_0_xlabel")
        leg_h = [
            Line2D([0], [0], marker="o", color=ADAPTED_LUMINANCE_PALETTE[0], markersize=4.4, linewidth=1.0, label="Mean ± 95% t-CI"),
            Line2D([0], [0], marker="D", color="none", markerfacecolor="white", markeredgecolor=ADAPTED_LUMINANCE_PALETTE[1], markersize=4.4, label="Median"),
        ]
        leg_c = ax.legend(handles=leg_h, loc="lower right", frameon=True, facecolor="#F8FAFC", edgecolor="#CBD5E1")
        _tag_legend_gids(leg_c, 0)
        n_tot_c = int(sum(s["n"] for s in summaries))
        test_res_c = compute_grouped_tests(df, gcol, ycol, [s["group"] for s in summaries], primary_family=primary_family)
        _set_panel_header(ax, "(a)", f"Sorted Comparison Across {len(summaries)} Categories (N={n_tot_c})", panel_idx=0)
        panels_manifest.append({
            "panel_id": "(a)",
            "panel_index": 0,
            "panel_type": "cleveland_dot_ci",
            "x_col": ycol,
            "y_col": gcol,
            "y_label": _lbl(ycol),
            "x_scale": "linear",
            "y_scale": "sorted_categorical",
            "xlim": [float(ax.get_xlim()[0]), float(ax.get_xlim()[1])],
            "ylim": [float(ax.get_ylim()[0]), float(ax.get_ylim()[1])],
            "zero_baseline_required": False,
            "zero_baseline_satisfied": True,
            "n_plotted": n_tot_c,
            "n_analyzed": n_tot_c,
            "group_summaries": summaries,
            "statistical_tests": test_res_c,
            "colorbar": {"present": False},
        })
        fig_title = custom_title or f"Sorted Cleveland Dot-and-Interval Comparison of {_lbl(ycol)} Across {_lbl(gcol)}"

    # 6. Longitudinal / Ordered Trend Ribbon (`ordered_trend_ribbon`)
    elif chart_kind == "ordered_trend_ribbon" and xcol and ycol:
        fig, ax = plt.subplots(1, 1, figsize=(width_in, 3.75), dpi=dpi, layout="constrained")
        fig.set_constrained_layout_pads(w_pad=0.06, h_pad=0.06)
        _style_scientific_axes(ax, grid_axis="both", panel_idx=0)
        is_grouped = bool(gcol and gcol in df.columns and 2 <= len(group_order) <= 8)
        series_defs: list[tuple[bool, str]] = (
            [(False, g) for g in group_order] if is_grouped else [(True, "Pooled Series")]
        )
        used_colors = [ADAPTED_LUMINANCE_PALETTE[i % len(ADAPTED_LUMINANCE_PALETTE)] for i in range(len(series_defs))]
        group_recs = []
        stratum_nodes_t: list[dict[str, Any]] = []
        singleton_cnt_t = 0
        n_tot_plot = 0
        is_dt_x = pd.api.types.is_datetime64_any_dtype(df[xcol])
        use_log_x = bool(enc.get("x_scale") == "log10_with_raw_ticks" and not is_dt_x)

        for gi, (is_pooled, g_label) in enumerate(series_defs):
            sub_g = df[[xcol, ycol]].dropna() if is_pooled else df.loc[df[gcol].astype(str) == g_label, [xcol, ycol]].dropna()
            sub_xy = sub_g.sort_values(by=xcol)
            if sub_xy.empty:
                continue
            n_tot_plot += int(len(sub_xy))
            c = used_colors[gi]
            m = MARKER_CYCLE[gi % len(MARKER_CYCLE)]
            ls = LINESTYLE_CYCLE[gi % len(LINESTYLE_CYCLE)]
            grp = sub_xy.groupby(xcol, sort=True)[ycol]
            xs_u, ym, ylo, yhi = [], [], [], []
            for k_val, ser in grp:
                st_k = _kernel_series_stats(ser.to_numpy(dtype=float))
                if st_k["mean"] is None:
                    continue
                xs_u.append(k_val)
                ym.append(st_k["mean"])
                ci_valid = bool(st_k["n"] >= 2 and st_k["ci95_low"] is not None and st_k["ci95_high"] is not None and (st_k["ci95_high"] - st_k["ci95_low"]) > 1e-15)
                if ci_valid:
                    ylo.append(st_k["ci95_low"])
                    yhi.append(st_k["ci95_high"])
                else:
                    singleton_cnt_t += 1
                    ylo.append(np.nan)
                    yhi.append(np.nan)
                stratum_nodes_t.append({
                    "series": g_label,
                    "x_value": str(k_val) if is_dt_x else float(k_val),
                    "n": st_k["n"],
                    "mean": st_k["mean"],
                    "sd": st_k["sd"],
                    "ci95_low": st_k["ci95_low"] if ci_valid else None,
                    "ci95_high": st_k["ci95_high"] if ci_valid else None,
                    "ci_drawn": ci_valid,
                    "median": st_k["median"],
                })
            sg = _safe_canvas_label(g_label, cmap_pts, alias_reg, used_aliases, prefix="Series")
            ln_t, = ax.plot(xs_u, ym, color=c, marker=m, linestyle=ls, markersize=4.0, linewidth=1.4, label=f"{sg} (n={len(sub_xy)})", zorder=4)
            ln_t.set_gid(f"panel_0_series_{_gid_slug(g_label)}")
            rb_poly = ax.fill_between(xs_u, ylo, yhi, color=c, alpha=0.20, zorder=2)
            rb_poly.set_gid(f"panel_0_ribbon_{_gid_slug(g_label)}")
            st_all = _kernel_series_stats(sub_xy[ycol].to_numpy(dtype=float))
            st_all["group"] = g_label
            st_all["is_pooled"] = is_pooled
            st_all["color_hex"] = c
            st_all["marker"] = m
            st_all["linestyle"] = str(ls)
            group_recs.append(st_all)

        sub_all = df[[xcol, ycol]].dropna() if not is_grouped else df[[gcol, xcol, ycol]].dropna()
        if use_log_x and not sub_all.empty and np.all(pd.to_numeric(sub_all[xcol], errors="coerce").dropna() > 0):
            ax.set_xscale("log")
            applied_xscale = "log10_with_raw_ticks"
        else:
            applied_xscale = "datetime" if is_dt_x else "linear"

        if len(sub_all) >= 3:
            x_rank = sub_all[xcol].astype("int64") if is_dt_x else pd.to_numeric(sub_all[xcol], errors="coerce")
            valid_m = x_rank.notna() & sub_all[ycol].notna()
            if int(valid_m.sum()) >= 3 and np.std(x_rank[valid_m]) > 0 and np.std(sub_all.loc[valid_m, ycol]) > 0:
                rho_t, p_t = stats.spearmanr(x_rank[valid_m], sub_all.loc[valid_m, ycol])
            else:
                rho_t, p_t = 0.0, 1.0
        else:
            rho_t, p_t = 0.0, 1.0

        ax.set_xlabel(_safe_canvas_label(_lbl(xcol), cmap_pts, alias_reg, used_aliases, prefix="TimeX")).set_gid("panel_0_xlabel")
        ax.set_ylabel(_safe_canvas_label(_lbl(ycol), cmap_pts, alias_reg, used_aliases, prefix="Y")).set_gid("panel_0_ylabel")
        leg_t = ax.legend(loc="best", frameon=True, facecolor="#F8FAFC", edgecolor="#CBD5E1")
        _tag_legend_gids(leg_t, 0)
        _set_panel_header(ax, "(a)", f"Ordered Trajectory (N={n_tot_plot}, Spearman ρ={float(rho_t):.3f}, {format_p_value(float(p_t))})", panel_idx=0)
        panels_manifest.append({
            "panel_id": "(a)",
            "panel_index": 0,
            "panel_type": "ordered_progression_ribbon",
            "summary_design": "longitudinal_or_ordered_trajectory",
            "x_col": xcol,
            "y_col": ycol,
            "group_col": gcol if is_grouped else None,
            "x_label": _lbl(xcol),
            "y_label": _lbl(ycol),
            "x_scale": applied_xscale,
            "y_scale": "linear",
            "xlim": [float(ax.get_xlim()[0]), float(ax.get_xlim()[1])] if not is_dt_x else None,
            "ylim": [float(ax.get_ylim()[0]), float(ax.get_ylim()[1])],
            "zero_baseline_required": False,
            "zero_baseline_satisfied": True,
            "median_trajectory_drawn": False,
            "singleton_nodes_gapped": singleton_cnt_t,
            "stratum_node_summaries": stratum_nodes_t,
            "n_plotted": int(n_tot_plot),
            "n_analyzed": int(n_tot_plot),
            "y_summary": _kernel_series_stats(sub_all[ycol].to_numpy(dtype=float)) if not sub_all.empty else _kernel_series_stats(np.array([])),
            "group_summaries": group_recs,
            "statistical_tests": {"spearman_rho": float(rho_t), "spearman_p": float(p_t)},
            "colorbar": {"present": False},
        })
        fig_title = custom_title or f"Ordered Trajectory & 95% Confidence Ribbon of {_lbl(ycol)} Over {_lbl(xcol)}"

    # 7. Annotated Correlation Heatmap (All 13+ features, WCAG luminance-calibrated cell text contrast!)
    elif chart_kind == "annotated_correlation_heatmap":
        cont_cols = list(role_summary["continuous_feature_columns"])[:24]
        sub_c = df[cont_cols].dropna()
        method = "spearman" if primary_family.startswith("nonparametric") else "pearson"
        disp_mode = decision.get("matrix_display_mode", "full_square")
        m_dim = len(cont_cols)
        corr_mat = np.eye(m_dim, dtype=float)
        p_holm_mat: list[list[float | None]] = [[None for _ in range(m_dim)] for _ in range(m_dim)]
        raw_pair_ps: list[float | None] = []
        pair_coords: list[tuple[int, int]] = []
        for i in range(m_dim):
            for j in range(i + 1, m_dim):
                xi = sub_c[cont_cols[i]].to_numpy(dtype=float)
                xj = sub_c[cont_cols[j]].to_numpy(dtype=float)
                if xi.size >= 3 and np.std(xi) > 0 and np.std(xj) > 0:
                    r_ij, p_ij = (stats.spearmanr(xi, xj) if method == "spearman" else stats.pearsonr(xi, xj))
                    r_val = float(r_ij) if np.isfinite(r_ij) else 0.0
                    p_val: float | None = float(p_ij) if np.isfinite(p_ij) else None
                else:
                    r_val, p_val = 0.0, None
                corr_mat[i, j] = corr_mat[j, i] = r_val
                raw_pair_ps.append(p_val)
                pair_coords.append((i, j))

        adj_pair_ps = holm_bonferroni_optional(raw_pair_ps)
        star_lookup: dict[tuple[int, int], str] = {}
        for (i, j), padj in zip(pair_coords, adj_pair_ps):
            p_holm_mat[i][j] = p_holm_mat[j][i] = (round(float(padj), 6) if padj is not None else None)
            st_star = p_to_stars(padj)
            star_lookup[(i, j)] = star_lookup[(j, i)] = ("" if st_star == "ns" else st_star)

        raw_hm_names = [
            _safe_canvas_label(re.sub(r"\s*\([^\)]*\)\s*$", "", _lbl(c)), cmap_pts, alias_reg, used_aliases, prefix="Var")
            for c in cont_cols
        ]
        orig_hm_names = [f"{c} [{_lbl(c)}]" for c in cont_cols]
        max_lbl_chars = 16 if m_dim <= 10 else 15
        short_lbls, hm_lookup = _collision_free_short_labels(raw_hm_names, orig_hm_names, max_len=max_lbl_chars)
        plotted_label_lookup.update(hm_lookup)

        fig_h = max(4.7, width_in * (0.88 if m_dim <= 10 else 0.96))
        fig, ax = plt.subplots(1, 1, figsize=(width_in, fig_h), dpi=dpi, layout="constrained")
        fig.set_constrained_layout_pads(w_pad=0.08, h_pad=0.06)
        ax.patch.set_gid("panel_0_frame")

        plot_mat = corr_mat.copy()
        if disp_mode == "lower_triangle_with_diagonal":
            mask_upper = np.triu(np.ones_like(plot_mat, dtype=bool), k=1)
            plot_mat = np.ma.array(plot_mat, mask=mask_upper)  # type: ignore[assignment]

        cmap_obj = matplotlib.colormaps["PuOr"].copy()
        cmap_obj.set_bad(color="white")
        norm_obj = matplotlib.colors.Normalize(vmin=-1.0, vmax=1.0)
        im = ax.imshow(plot_mat, cmap=cmap_obj, norm=norm_obj, aspect="equal")
        im.set_gid("panel_0_heatmap_image")
        cbar = fig.colorbar(im, ax=ax, fraction=0.042, pad=0.03)
        cbar.set_label(f"Pooled {method.title()} Correlation [-1.00, +1.00]", fontsize=max(7.0, preset["base_pt"] - 0.6))
        cbar.ax.tick_params(labelsize=7.0)

        ax.set_xticks(range(m_dim))
        ax.set_yticks(range(m_dim))
        ax.set_xticklabels(short_lbls, rotation=36, ha="right", rotation_mode="anchor", fontsize=7.0)
        ax.set_yticklabels(short_lbls, fontsize=7.0)
        for ti, t_lbl in enumerate(ax.get_xticklabels()):
            t_lbl.set_gid(f"panel_0_xtick_{ti}")
        for ti, t_lbl in enumerate(ax.get_yticklabels()):
            t_lbl.set_gid(f"panel_0_ytick_{ti}")

        draw_stars = bool(m_dim <= 9)
        cell_contrast_records: list[dict[str, Any]] = []
        min_cell_wcag = float("inf")
        for r_i in range(m_dim):
            for c_j in range(m_dim):
                if disp_mode == "lower_triangle_with_diagonal" and c_j > r_i:
                    continue
                val = float(corr_mat[r_i, c_j])
                rgba = cmap_obj(norm_obj(val))
                txt_col, bg_hex, wcag_cr = _best_text_color_for_rgba(rgba)
                min_cell_wcag = min(min_cell_wcag, wcag_cr)
                star_s = "" if (r_i == c_j or not draw_stars) else star_lookup.get((r_i, c_j), "")
                cell_s = f"{val:.2f}{star_s}" if draw_stars else f"{val:.2f}"
                t_cell = ax.text(c_j, r_i, cell_s, ha="center", va="center", color=txt_col, fontsize=7.0)
                t_cell.set_gid(f"panel_0_hmcell_{r_i}_{c_j}")
                cell_contrast_records.append({
                    "row": r_i,
                    "col": c_j,
                    "value": round(val, 6),
                    "text": cell_s,
                    "bg_hex": bg_hex,
                    "text_hex": txt_col,
                    "wcag_contrast_ratio": wcag_cr,
                })

        _set_panel_header(
            ax, "(a)", f"Pooled {method.title()} Correlation Matrix ({m_dim}×{m_dim}, N={len(sub_c)})",
            panel_idx=0,
        )
        used_colors = [ADAPTED_LUMINANCE_PALETTE[0], ADAPTED_LUMINANCE_PALETTE[1]]
        panels_manifest.append({
            "panel_id": "(a)",
            "panel_index": 0,
            "panel_type": "correlation_heatmap",
            "association_scope": "pooled_across_all_complete_rows",
            "display_mode": disp_mode,
            "corr_method": method,
            "columns": cont_cols,
            "plotted_label_lookup": hm_lookup,
            "holm_family_size": sum(1 for p in raw_pair_ps if p is not None),
            "stars_drawn_in_cells": draw_stars,
            "min_cell_text_wcag_contrast": round(min_cell_wcag, 3) if math.isfinite(min_cell_wcag) else None,
            "cell_annotations": cell_contrast_records,
            "corr_matrix": [[round(float(corr_mat[i, j]), 6) for j in range(m_dim)] for i in range(m_dim)],
            "p_holm_matrix": p_holm_mat,
            "x_scale": "matrix",
            "y_scale": "matrix",
            "zero_baseline_required": False,
            "zero_baseline_satisfied": True,
            "n_plotted": int(len(sub_c)),
            "n_analyzed": int(len(sub_c)),
            "colorbar": {"present": True, "cmap": "PuOr", "vmin": -1.0, "vmax": 1.0, "label": f"Pooled {method.title()} correlation"},
        })
        fig_title = custom_title or f"Complete {m_dim}×{m_dim} Pooled {method.title()} Correlation Matrix"

    # 8. Univariate Distribution & Normal Q-Q Diagnostic (with honest unavailable Q-Q panel when n<3 or sd==0!)
    elif chart_kind == "univariate_distribution_diagnostic" and ycol:
        used_colors = [ADAPTED_LUMINANCE_PALETTE[0], ADAPTED_LUMINANCE_PALETTE[1]]
        fig, (ax_h, ax_q) = plt.subplots(1, 2, figsize=(width_in, 3.45), dpi=dpi, layout="constrained")
        fig.set_constrained_layout_pads(w_pad=0.05, h_pad=0.06, wspace=0.05)
        _style_scientific_axes(ax_h, grid_axis="y", panel_idx=0)
        _style_scientific_axes(ax_q, grid_axis="both", panel_idx=1)
        yv = df[ycol].dropna().to_numpy(dtype=float)
        yv = yv[np.isfinite(yv)]
        yst = _kernel_series_stats(yv)
        y_unit_u = _unit_of(ycol)
        dens_unit_u = f"{y_unit_u}⁻¹" if y_unit_u else None
        dens_lbl_u = f"Probability Density ({dens_unit_u})" if dens_unit_u else "Probability Density"
        hist_bins_u = 0
        dens_int_u = 0.0

        if yv.size > 0 and yst["sd"] is not None and yst["sd"] > 1e-12:
            d_u, b_u, _ = ax_h.hist(yv, bins="auto", density=True, color="#47B0E0", alpha=0.58, edgecolor="#0A2642", linewidth=0.6, zorder=2)
            hist_bins_u = int(len(d_u))
            dens_int_u = round(float(np.sum(d_u * np.diff(b_u))), 5)
            if yv.size >= 8:
                kde = stats.gaussian_kde(yv)
                yg = np.linspace(yst["min"], yst["max"], 140)
                ax_h.plot(yg, kde(yg), color="#0A2642", linewidth=1.5, zorder=3, label="KDE")
            ax_h.axvline(yst["mean"], color="#B34700", linestyle="-", linewidth=1.3, label=f"Mean ({yst['mean']:.3g})")
            ax_h.axvline(yst["median"], color="#0A2642", linestyle="--", linewidth=1.3, label=f"Median ({yst['median']:.3g})")
            ax_h.set_ylim(0.0, ax_h.get_ylim()[1] * 1.18)
            leg_u = ax_h.legend(loc="upper right", frameon=True, facecolor="#FFFFFFEE", edgecolor="#CBD5E1", fontsize=7.0)
            _tag_legend_gids(leg_u, 0)
        elif yv.size > 0:
            ax_h.axvline(yst["mean"], color="#B34700", linestyle="-", linewidth=1.5, label=f"Constant value ({yst['mean']:.3g}, n={yv.size})")
            ax_h.set_ylim(0.0, 1.0)
            leg_u = ax_h.legend(loc="upper right", frameon=True, facecolor="#FFFFFFEE", edgecolor="#CBD5E1", fontsize=7.0)
            _tag_legend_gids(leg_u, 0)
        else:
            ax_h.set_ylim(0.0, 1.0)
            ax_h.text(0.5, 0.5, "No valid observations (N=0)", transform=ax_h.transAxes, ha="center", va="center", fontsize=7.5)

        ax_h.set_xlabel(_safe_canvas_label(_lbl(ycol), cmap_pts, alias_reg, used_aliases, prefix="Y")).set_gid("panel_0_xlabel")
        ax_h.set_ylabel(_safe_canvas_label(dens_lbl_u, cmap_pts, alias_reg, used_aliases, prefix="DensY")).set_gid("panel_0_ylabel")
        _set_panel_header(ax_h, "(a)", f"Density & KDE (N={yv.size})", panel_idx=0)

        qq_available = bool(yv.size >= 3 and yst["sd"] is not None and yst["sd"] > 1e-12)
        qq_r: float | None = None
        qq_slope: float | None = None
        qq_intercept: float | None = None
        qq_unavail_reason: str | None = None
        if qq_available:
            (osm, osr), (slope, intercept, r_qq) = stats.probplot(yv, dist="norm")
            qq_r, qq_slope, qq_intercept = float(r_qq), float(slope), float(intercept)
            sc_q = ax_q.scatter(osm, osr, s=12.5, c="#0A2642", alpha=0.75, edgecolors="none", zorder=3)
            sc_q.set_gid("panel_1_qq_points")
            xs_q = np.array([float(np.min(osm)), float(np.max(osm))])
            ln_q, = ax_q.plot(xs_q, intercept + slope * xs_q, color="#B34700", linewidth=1.4, label=f"Normal fit (r={r_qq:.3f})")
            ln_q.set_gid("panel_1_qq_line")
            leg_q = ax_q.legend(loc="lower right", frameon=True, facecolor="#FFFFFFEE", edgecolor="#CBD5E1", fontsize=7.0)
            _tag_legend_gids(leg_q, 1)
            ax_q.set_xlabel("Theoretical Normal Quantiles").set_gid("panel_1_xlabel")
            ax_q.set_ylabel(_safe_canvas_label(_lbl(ycol), cmap_pts, alias_reg, used_aliases, prefix="Y")).set_gid("panel_1_ylabel")
            _set_panel_header(ax_q, "(b)", f"Normal Q-Q Plot (N={yv.size})", panel_idx=1)
        else:
            # Explicit unavailable Q-Q panel: NEVER plot sample indices under a "Theoretical Normal Quantiles" axis!
            qq_unavail_reason = (
                f"insufficient_sample_size_n={yv.size}_requires_ge_3"
                if yv.size < 3
                else "constant_zero_variance_sample_quantiles_degenerate"
            )
            ax_q.set_xticks([])
            ax_q.set_yticks([])
            unavail_txt = ax_q.text(
                0.5, 0.5,
                f"Normal Q-Q Diagnostic Unavailable\n(N = {yv.size}; requires N >= 3 with non-zero variance)",
                transform=ax_q.transAxes, ha="center", va="center", fontsize=7.5, color="#334155",
                bbox={"boxstyle": "round,pad=0.35", "facecolor": "#F8FAFC", "edgecolor": "#CBD5E1", "linewidth": 0.8},
            )
            unavail_txt.set_gid("panel_1_qq_unavailable_notice")
            _set_panel_header(ax_q, "(b)", "Normal Q-Q Diagnostic (Unavailable)", panel_idx=1)

        panels_manifest.append({
            "panel_id": "(a)",
            "panel_index": 0,
            "panel_type": "target_distribution_diagnostic",
            "x_col": ycol,
            "y_col": ycol,
            "y_label": _lbl(ycol),
            "y_unit": y_unit_u,
            "density_unit": dens_unit_u,
            "x_scale": "linear",
            "y_scale": "linear_density",
            "xlim": [float(ax_h.get_xlim()[0]), float(ax_h.get_xlim()[1])],
            "ylim": [float(ax_h.get_ylim()[0]), float(ax_h.get_ylim()[1])],
            "zero_baseline_required": True,
            "zero_baseline_satisfied": bool(abs(ax_h.get_ylim()[0]) <= 1e-9),
            "hist_bin_count": hist_bins_u,
            "hist_density_integral": dens_int_u,
            "n_plotted": int(yv.size),
            "n_analyzed": int(yv.size),
            "y_summary": yst,
            "colorbar": {"present": False},
        })
        panels_manifest.append({
            "panel_id": "(b)",
            "panel_index": 1,
            "panel_type": "normal_qq_diagnostic",
            "qq_available": qq_available,
            "qq_unavailable_reason": qq_unavail_reason,
            "y_col": ycol,
            "y_label": _lbl(ycol),
            "x_scale": "theoretical_normal_quantiles" if qq_available else "unavailable",
            "y_scale": "ordered_observations" if qq_available else "unavailable",
            "ylim": [float(ax_q.get_ylim()[0]), float(ax_q.get_ylim()[1])],
            "zero_baseline_required": False,
            "zero_baseline_satisfied": True,
            "n_plotted": int(yv.size) if qq_available else 0,
            "n_analyzed": int(yv.size),
            "qq_r": qq_r,
            "qq_slope": qq_slope,
            "qq_intercept": qq_intercept,
            "shapiro_p": yst.get("shapiro_p"),
            "colorbar": {"present": False},
        })
        fig_title = custom_title or f"Univariate Distribution & Normality Diagnostics for {_lbl(ycol)}"

    # 9. Categorical Frequency & Proportion Summary
    elif chart_kind == "cleveland_category_counts" and xcol:
        used_colors = [ADAPTED_LUMINANCE_PALETTE[0]]
        vc = df[xcol].dropna().astype(str).value_counts()
        cats = list(vc.index)[::-1]
        counts = [int(vc[c]) for c in cats]
        n_tot = max(1, sum(counts))
        fig_h = max(2.9, 0.30 * len(cats) + 0.95)
        fig, ax = plt.subplots(1, 1, figsize=(width_in, fig_h), dpi=dpi, layout="constrained")
        fig.set_constrained_layout_pads(w_pad=0.06, h_pad=0.06)
        _style_scientific_axes(ax, grid_axis="x", panel_idx=0)
        y_idx = np.arange(len(cats), dtype=float)
        bars = ax.barh(y_idx, counts, height=0.55, color="#0A2642", alpha=0.82, edgecolor=STROKE_DARK, linewidth=0.6, zorder=3)
        for bi, b_patch in enumerate(bars):
            b_patch.set_gid(f"panel_0_bar_{_gid_slug(cats[bi])}")
        ax.set_xlim(0.0, max(counts, default=1) * 1.32)
        for yi, (c_nm, cnt) in enumerate(zip(cats, counts)):
            t_cnt = ax.text(cnt + max(counts, default=1) * 0.02, yi, f"n={cnt} ({100.0*cnt/n_tot:.1f}%)", va="center", ha="left", fontsize=7.2)
            t_cnt.set_gid(f"panel_0_count_{_gid_slug(c_nm)}")
        ax.set_yticks(y_idx)
        ax.set_yticklabels([_safe_canvas_label(c, cmap_pts, alias_reg, used_aliases, prefix="Cat") for c in cats])
        for ti, t_lbl in enumerate(ax.get_yticklabels()):
            t_lbl.set_gid(f"panel_0_ytick_{ti}")
        ax.set_xlabel("Observation Count (Zero-Anchored Baseline)").set_gid("panel_0_xlabel")
        _set_panel_header(ax, "(a)", f"Category Frequencies (Total N={sum(counts)})", panel_idx=0)
        panels_manifest.append({
            "panel_id": "(a)",
            "panel_index": 0,
            "panel_type": "cleveland_category_counts",
            "x_col": xcol,
            "x_label": _lbl(xcol),
            "x_scale": "linear_count",
            "y_scale": "categorical",
            "xlim": [float(ax.get_xlim()[0]), float(ax.get_xlim()[1])],
            "zero_baseline_required": True,
            "zero_baseline_satisfied": bool(abs(ax.get_xlim()[0]) <= 1e-9),
            "n_plotted": int(sum(counts)),
            "n_analyzed": int(sum(counts)),
            "category_counts": {c: int(vc[c]) for c in cats},
            "colorbar": {"present": False},
        })
        fig_title = custom_title or f"Category Frequency Distribution of {_lbl(xcol)}"

    else:
        raise ValueError(f"Unsupported or incomplete chart configuration: chart='{chart_kind}', x='{xcol}', y='{ycol}', group='{gcol}'")

    # Pre-save renderer bounding-box audit & automatic height-expansion resolver (keeping exact requested width_in!)
    layout_audit = _collect_and_check_layout_bboxes(fig)
    for _attempt in range(2):
        if layout_audit["passed"]:
            break
        cur_w, cur_h = fig.get_size_inches()
        fig.set_size_inches(width_in, float(cur_h) * 1.15)
        layout_audit = _collect_and_check_layout_bboxes(fig)

    visible_pts = [
        float(t.get_fontsize())
        for t in fig.findobj(Text)
        if t.get_visible() and str(t.get_text()).strip() != ""
    ]
    actual_min_pt = float(min(visible_pts)) if visible_pts else float(preset["min_pt"])

    # Export with EXACT journal column width (no `bbox_inches="tight"` distortion!)
    pdf_path = out_dir / f"{figure_stem}.pdf"
    svg_path = out_dir / f"{figure_stem}.svg"
    png_path = out_dir / f"{figure_stem}.png"
    for target, fmt in ((pdf_path, "pdf"), (svg_path, "svg"), (png_path, "png")):
        fig.savefig(target, format=fmt, dpi=dpi, facecolor="white")
    plt.close(fig)

    font_info["actual_min_rendered_fontsize_pt"] = round(actual_min_pt, 2)
    return (
        font_info,
        panels_manifest,
        alias_reg,
        plotted_label_lookup,
        (used_colors or ADAPTED_LUMINANCE_PALETTE[:3]),
        actual_min_pt,
        fig_title,
        layout_audit,
    )
# === END STANDALONE KERNEL ===


def _extract_standalone_kernel_source() -> str:
    src = Path(__file__).read_text(encoding="utf-8")
    m = re.search(r"# === BEGIN STANDALONE KERNEL ===\n(.*?)\n# === END STANDALONE KERNEL ===", src, re.DOTALL)
    if not m:
        raise RuntimeError("Standalone kernel markers missing in pub_plotter.py")
    return m.group(1)


def generate_standalone_reproduce_script(
    audit_report: dict[str, Any],
    decision: dict[str, Any],
    figure_stem: str = "figure_main",
    custom_title: str | None = None,
) -> str:
    """Emit a 100% standalone, SHA-256-verifying, shared-loader Python reproduction script."""
    col_labels = {cp["name"]: cp["display_label"] for cp in audit_report["columns"]}
    col_units = {cp["name"]: cp["unit"] for cp in audit_report["columns"]}
    cfg_payload = sanitize_for_strict_json({
        "data_source_path": audit_report["provenance"]["source_path"],
        "source_sha256": audit_report["provenance"]["source_sha256"],
        "selected_table": audit_report["provenance"].get("selected_table"),
        "executed_sql": audit_report["provenance"].get("executed_sql"),
        "dedup_policy": audit_report["dedup_policy"],
        "primary_id_columns": audit_report["role_summary"]["primary_id_columns"],
        "role_summary": audit_report["role_summary"],
        "col_labels": col_labels,
        "col_units": col_units,
        "decision": decision,
        "figure_stem": figure_stem,
        "custom_title": custom_title,
        "recorded_runtime_versions": _kernel_runtime_versions(),
    })
    cfg_literal = repr(json.dumps(cfg_payload, ensure_ascii=False, allow_nan=False))
    kernel_code = _extract_standalone_kernel_source()

    return f'''#!/usr/bin/env python3
"""Standalone Reproducible Scientific Figure Script (Zero External Skill Dependencies).

Dependencies: Python >= 3.10, numpy, pandas, scipy, matplotlib (standard scientific Python stack).
Verifies source SHA-256 integrity, applies the shared loader/cleaning/dedup kernel, recomputes
plotted statistics dynamically from source rows, and reproduces exact .pdf, .svg, and 350 DPI .png.

Usage:
    python {figure_stem if figure_stem != "figure_main" else "plot"}_reproduce.py [--data PATH] [--out-dir DIR] [--skip-hash-check]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

{kernel_code}

CONFIG: dict[str, Any] = json.loads({cfg_literal})


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_and_clean_source(data_path: Path, verify_hash: bool = True) -> tuple[pd.DataFrame, str]:
    if not data_path.is_file():
        raise FileNotFoundError(f"Source dataset not found: {{data_path}}")
    actual_sha = _sha256(data_path)
    expected_sha = CONFIG.get("source_sha256")
    if verify_hash and expected_sha and actual_sha != expected_sha:
        raise ValueError(
            f"Source SHA-256 digest mismatch! Expected {{expected_sha}}, got {{actual_sha}}. "
            "Pass --skip-hash-check if running on a modified dataset."
        )
    with data_path.open("rb") as fh:
        is_db = fh.read(16) == b"SQLite format 3\\x00"
    if is_db:
        uri = data_path.resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        try:
            sql = CONFIG.get("executed_sql")
            if not sql:
                tbl = str(CONFIG.get("selected_table") or "").replace(\'"\', \'""\')
                sql = f\'SELECT * FROM "{{tbl}}"\'
            df = pd.read_sql_query(sql, conn)
        finally:
            conn.close()
    elif data_path.suffix.lower() in (".json", ".jsonl"):
        if data_path.suffix.lower() == ".jsonl":
            df = pd.read_json(data_path, lines=True)
        else:
            raw_j = json.loads(data_path.read_text(encoding="utf-8"))
            df = _kernel_parse_wrapped_json(raw_j)
    elif data_path.suffix.lower() == ".parquet":
        df = pd.read_parquet(data_path)
    else:
        raw_b = data_path.read_bytes()
        txt = None
        for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
            try:
                txt = raw_b.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if txt is None:
            txt = raw_b.decode("utf-8", errors="replace")
        sep = _kernel_detect_csv_delimiter(txt[:8192], ext=data_path.suffix.lower())
        df = pd.read_csv(io.StringIO(txt), sep=sep, dtype=str, keep_default_na=False)

    # Pre-clean raw exact duplicate mask (matches `data_profiler.py` `drop_exact` semantics!)
    raw_tok_df = pd.DataFrame({{str(c): df[c].map(_kernel_raw_token) for c in df.columns}}, index=df.index)
    raw_full_excess_mask = raw_tok_df.duplicated(keep="first")

    for col in df.columns:
        s = df[col]
        if pd.api.types.is_object_dtype(s) or pd.api.types.is_string_dtype(s):
            st = s.map(lambda v: v.strip() if isinstance(v, str) else v)
            st = st.mask(st.map(lambda v: isinstance(v, str) and v.lower() in KERNEL_SENTINEL_MISSING), np.nan)
            nn = st.dropna()
            if len(nn) > 0:
                has_lz = bool(nn.map(lambda v: isinstance(v, str) and bool(KERNEL_LEADING_ZERO_RE.match(v))).any())
                if not has_lz:
                    pnum = pd.to_numeric(nn, errors="coerce")
                    if float(pnum.notna().mean()) >= 0.92:
                        full_n = pd.to_numeric(st, errors="coerce")
                        if float(full_n.dropna().map(lambda v: float(v).is_integer()).mean()) == 1.0 and full_n.notna().all():
                            df[col] = full_n.astype(np.int64)
                        else:
                            df[col] = full_n
                        continue
                if str(col) in CONFIG["role_summary"].get("datetime_columns", []):
                    df[col] = pd.to_datetime(st, errors="coerce", format="mixed")
                    continue
            df[col] = st
    for col in df.select_dtypes(include=[np.number]).columns:
        df[col] = df[col].replace([np.inf, -np.inf], np.nan)

    ded_pol = CONFIG.get("dedup_policy", "preserve_and_flag")
    if ded_pol == "drop_exact":
        df = df.loc[~raw_full_excess_mask].reset_index(drop=True)
    elif ded_pol == "drop_feature_duplicates":
        non_id = [c for c in df.columns if str(c) not in set(CONFIG.get("primary_id_columns") or [])]
        if non_id:
            df = df.loc[~df.duplicated(subset=non_id, keep="first")].reset_index(drop=True)
    return df, actual_sha


def reproduce(data_path: Path, out_dir: Path, verify_hash: bool = True) -> dict[str, Any]:
    df, sha = _load_and_clean_source(data_path, verify_hash=verify_hash)
    recomputed_dec = _kernel_recompute_decision_tables(df, CONFIG["role_summary"], CONFIG["decision"])
    font_info, panels, aliases, lbl_lookup, colors, min_pt, title, layout_aud = _render_kernel_figure(
        df=df,
        col_labels=CONFIG["col_labels"],
        col_units=CONFIG.get("col_units", {{}}),
        role_summary=CONFIG["role_summary"],
        decision=recomputed_dec,
        out_dir=out_dir,
        figure_stem="reproduced_figure",
        custom_title=CONFIG.get("custom_title"),
    )
    rep_manifest = _kernel_sanitize_json({{
        "figure_title": title,
        "recommended_chart": recomputed_dec["recommended_chart"],
        "verified_source_sha256": sha,
        "n_rows_cleaned": int(len(df)),
        "runtime_versions": _kernel_runtime_versions(),
        "font_audit": font_info,
        "renderer_layout_audit": layout_aud,
        "actual_min_rendered_fontsize_pt": min_pt,
        "plotted_label_lookup": lbl_lookup,
        "panels": panels,
    }})
    (out_dir / "reproduced_manifest.json").write_text(
        json.dumps(rep_manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\\n",
        encoding="utf-8",
    )
    return rep_manifest


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Reproduce publication figure from original data")
    ap.add_argument("--data", type=Path, default=Path(CONFIG["data_source_path"]))
    ap.add_argument("--out-dir", type=Path, default=Path("."))
    ap.add_argument("--skip-hash-check", action="store_true")
    args = ap.parse_args()
    res = reproduce(args.data, args.out_dir, verify_hash=not args.skip_hash_check)
    print(json.dumps({{"status": "reproduced", "panel_count": len(res["panels"]), "sha256_verified": not args.skip_hash_check}}, ensure_ascii=False))
'''


def build_per_panel_caption_records(
    audit_report: dict[str, Any],
    decision: dict[str, Any],
    manifest: dict[str, Any],
) -> list[dict[str, Any]]:
    """Build structured per-panel caption records with exact population, units, marks, foregrounded family, and manifest path."""
    prov = audit_report["provenance"]
    src_name = Path(prov["source_path"]).name
    tbl_name = prov.get("selected_table")
    src_locator = f"{src_name}#{tbl_name}" if tbl_name else src_name
    manifest_filename = Path(manifest["exported_files"]["manifest"]).name
    primary_family = decision.get("statistical_overlay_spec", {}).get("primary_inference_family", "nonparametric_rank_based")
    col_units = {cp["name"]: cp["unit"] for cp in audit_report["columns"]}

    records: list[dict[str, Any]] = []
    for p in manifest["panels"]:
        pid = str(p.get("panel_id") or "(a)")
        ptype = str(p["panel_type"])

        if ptype == "raincloud_grouped_comparison":
            ycol = p["y_col"]
            unit_str = col_units.get(ycol) or "unit unspecified"
            g_parts = []
            for gs in p["group_summaries"]:
                if gs["n"] == 0 or gs["mean"] is None:
                    g_parts.append(f"{gs['group']} ($n = 0$, no valid observations)")
                elif gs["n"] == 1 or not gs.get("ci_drawn"):
                    g_parts.append(f"{gs['group']} ($n = {gs['n']}$, value $= {gs['mean']:.3g}$, 95% CI omitted)")
                else:
                    g_parts.append(
                        f"{gs['group']} ($n = {gs['n']}$, Mean $\\pm$ SD $= {gs['mean']:.3g} \\pm {gs['sd']:.3g}$, "
                        f"95% $t$-CI $[{gs['ci95_low']:.3g}, {gs['ci95_high']:.3g}]$, Median $= {gs['median']:.3g}$, IQR $[{gs['q1']:.3g}, {gs['q3']:.3g}]$)"
                    )
            st_tests = p.get("statistical_tests", {})
            onp = st_tests.get("omnibus_nonparametric") or {}
            op = st_tests.get("omnibus_parametric") or {}
            # Lead with the foregrounded family selected by within-group normality & homoscedasticity!
            fg = op if (primary_family == "parametric_normal_theory" and op.get("available")) else (onp if onp.get("available") else op)
            bg = onp if (fg is op) else op
            fw_h = st_tests.get("feature_wide_omnibus_holm") or {}
            if fg and fg.get("available"):
                fw_p = fw_h.get("parametric_p_holm_across_features") if (fg is op) else fw_h.get("nonparametric_p_holm_across_features")
                fw_clause = (
                    f", feature-wide Holm $p_{{\\text{{holm}}}} = {fw_p:.2e}$ (family $M = {fw_h['family_size']}$)"
                    if (fw_h.get("family_size", 1) > 1 and fw_p is not None)
                    else ""
                )
                test_clause = (
                    f"Primary omnibus {fg['method']} ${fg['statistic_name']} = {fg['statistic']:.3f}$ "
                    f"({format_p_value(fg['p_raw'])}{fw_clause}, `{fg['effect_size_name']}` $= {fg['effect_size']:.3f}$)"
                )
                if bg and bg.get("available"):
                    test_clause += f"; secondary {bg['method']} ${bg['statistic_name']} = {bg['statistic']:.3f}$ ({format_p_value(bg['p_raw'])})"
            else:
                test_clause = "Omnibus hypothesis test unavailable (constant or singleton groups)"

            drawn_b = st_tests.get("brackets_drawn_on_panel") or []
            tab_only = st_tests.get("additional_significant_pairs_tabulated_only") or []
            corr_scope = (
                f"Within-feature Holm-Bonferroni pairwise brackets drawn: {', '.join(drawn_b) if drawn_b else 'none'}"
                + (f" (additional significant pairs tabulated in `{manifest_filename}`: {', '.join(tab_only)})" if tab_only else "")
            )
            pop_str = (
                f"N = {p['n_analyzed']} (display subsampled to {p['n_points_drawn']} jittered points)"
                if p.get("display_subsampled")
                else f"N = {p['n_analyzed']}"
            )
            prose = (
                f"**{pid}** `{p['y_label']}` by `{p['x_col']}` ({pop_str}; unit: `{unit_str}`; source: `{src_locator}`): "
                f"half-violin KDE ($n \\ge 8$), IQR box with median line and $1.5\\times\\text{{IQR}}$ whiskers, jittered observations, "
                f"and white diamond `◆` Mean $\\pm$ two-sided 95% $t$-CI ($n \\ge 2$). Group summaries: {'; '.join(g_parts)}. "
                f"{test_clause}. {corr_scope}."
            )
            records.append({
                "panel_id": pid,
                "panel_type": ptype,
                "population_n": int(p["n_analyzed"]),
                "units": unit_str,
                "marks_and_intervals": "Half-violin KDE + median/IQR box + jittered points + diamond Mean ± two-sided 95% t-CI (omitted if n<2)",
                "foregrounded_test_family": primary_family,
                "statistical_test_summary": test_clause,
                "correction_scope": corr_scope,
                "source_locator": src_locator,
                "manifest_file": manifest_filename,
                "rendered_markdown": prose,
            })

        elif ptype == "standardized_zscore_profile":
            feats = p.get("features", [])
            g_map = ", ".join(f"{gs['group']} ($n = {gs['n']}$, marker `{gs['marker']}`, `{gs['color_hex']}`)" for gs in p.get("group_summaries", []))
            prose = (
                f"**{pid}** Horizontal {len(feats)}-feature cultivar dot-and-interval standardized profile "
                f"($N = {p['n_analyzed']}$; unit: dimensionless pooled-sample $Z = (x - \\mu_{{\\text{{pooled}}}})/s_{{\\text{{pooled}}}}$ using pooled sample SD $s_{{\\text{{pooled}}}}$ across all valid observations; source: `{src_locator}`): "
                f"unconnected group point estimates show group standardized means with pointwise two-sided 95% $t$-CIs ($\\bar{{Z}}_g \\pm t_{{0.975, n_g-1}}\\cdot s_{{Z,g}}/\\sqrt{{n_g}}$; interval bars omitted for singleton/zero-variance cells, which are marked separately with open symbols) "
                f"relative to the dashed zero reference ($Z = 0$). Groups: {g_map}. Feature labels carry omnibus stars adjusted via Holm-Bonferroni across all $M = {len(feats)}$ features (full numerical matrix in `{manifest_filename}`)."
            )
            records.append({
                "panel_id": pid,
                "panel_type": ptype,
                "population_n": int(p["n_analyzed"]),
                "units": "dimensionless pooled-sample SD Z-score",
                "marks_and_intervals": "Unconnected horizontal group Z-means ± pointwise two-sided 95% t-CI using pooled sample SD (open symbol without interval bar when n<2)",
                "foregrounded_test_family": primary_family,
                "statistical_test_summary": f"Feature-wide omnibus {primary_family} ranking across {len(feats)} features",
                "correction_scope": f"Holm-Bonferroni across M = {len(feats)} features",
                "source_locator": src_locator,
                "manifest_file": manifest_filename,
                "rendered_markdown": prose,
            })

        elif ptype == "bivariate_ols_scatter":
            x_u = col_units.get(p["x_col"]) or "unit unspecified"
            y_u = col_units.get(p["y_col"]) or "unit unspecified"
            cb = p.get("colorbar", {})
            cat_leg = p.get("categorical_legend_entries") or []
            if cb.get("present"):
                enc_clause = f"; point color encodes continuous `{cb['label']}` via perceptual `cividis` colorbar $[{cb['vmin']:.3g}, {cb['vmax']:.3g}]$"
            elif cat_leg:
                cmap_str = ", ".join(f"{e['group']} ($n={e['n']}$, marker `{e['marker']}`, `{e['color_hex']}`)" for e in cat_leg)
                enc_clause = f"; discrete point color & marker shape encode `{p.get('color_col_used')}`: {cmap_str}"
            else:
                enc_clause = ""
            st = p["statistical_tests"]
            ols_clause = (
                f"Solid line shows ordinary least-squares fit (slope $= {p['ols_slope']:.4g}$, intercept $= {p['ols_intercept']:.4g}$) with shaded two-sided 95% confidence band of conditional mean $E[Y|X]$; "
                if p.get("ols_band_drawn") and p.get("ols_slope") is not None
                else ""
            )
            prose = (
                f"**{pid}** Unadjusted bivariate relationship between `{p['x_label']}` (unit: `{x_u}`) and `{p['y_label']}` (unit: `{y_u}`) "
                f"($N = {p['n_analyzed']}$; source: `{src_locator}`{enc_clause}): {ols_clause}"
                f"Pearson $r = {st['pearson_r']:.3f}$ ({format_p_value(st['pearson_p'])}, $R^2 = {st['r_squared']:.3f}$), "
                f"Spearman $\\rho = {st['spearman_rho']:.3f}$ ({format_p_value(st['spearman_p'])}; details in `{manifest_filename}`)."
            )
            records.append({
                "panel_id": pid,
                "panel_type": ptype,
                "population_n": int(p["n_analyzed"]),
                "units": f"x: {x_u}, y: {y_u}",
                "marks_and_intervals": "Observed scatter + OLS regression line + 95% conditional-mean E[Y|X] confidence band",
                "foregrounded_test_family": primary_family,
                "statistical_test_summary": f"Pearson r={st['pearson_r']:.3f} ({format_p_value(st['pearson_p'])}), Spearman rho={st['spearman_rho']:.3f} ({format_p_value(st['spearman_p'])})",
                "correction_scope": "Single primary bivariate pair (unadjusted)",
                "source_locator": src_locator,
                "manifest_file": manifest_filename,
                "rendered_markdown": prose,
            })

        elif ptype == "cross_sectional_stratum_points":
            x_u = col_units.get(p["x_col"]) or "unit unspecified"
            y_u = col_units.get(p["y_col"]) or "unit unspecified"
            st = p["statistical_tests"]
            nodes = p.get("stratum_node_summaries") or []
            sg_cnt = int(p.get("singleton_nodes_without_ci", 0))
            node_brief = ", ".join(f"{nd.get('raw_label', nd.get('x_value'))} ($n={nd['n']}$, mean $={nd['mean']:.2f}$)" for nd in nodes[:14])
            sg_clause = f"; {sg_cnt} singleton stratum ($n = 1$) omits undefined 95% CI bar and is marked with an open circle" if sg_cnt > 0 else ""
            prose = (
                f"**{pid}** Unconnected cross-sectional stratum summary of `{p['y_label']}` (unit: `{y_u}`) across {len(nodes)} distinct `{p['x_label']}` cohorts (unit: `{x_u}`, ordered raw values with non-uniform intervals; "
                f"$N = {p['n_analyzed']}$; source: `{src_locator}`): jittered observations, horizontal stratum median ticks ($n \\ge 3$), and unconnected vertical Mean $\\pm$ two-sided 95% $t$-CI marks ($n \\ge 2$, zero cross-cohort interpolation lines/ribbons{sg_clause}). "
                f"Strata: {node_brief}. Unadjusted rank trend Spearman $\\rho = {st['spearman_rho']:.3f}$ ({format_p_value(st['spearman_p'])}; full node table in `{manifest_filename}`)."
            )
            records.append({
                "panel_id": pid,
                "panel_type": ptype,
                "population_n": int(p["n_analyzed"]),
                "units": f"x: {x_u}, y: {y_u}",
                "marks_and_intervals": "Unconnected cross-sectional points + median tick + Mean ± two-sided 95% t-CI (singleton n=1 interval omitted; zero connecting lines)",
                "foregrounded_test_family": "nonparametric_rank_based",
                "statistical_test_summary": f"Spearman rho={st['spearman_rho']:.3f} ({format_p_value(st['spearman_p'])})",
                "correction_scope": "Cross-sectional stratum descriptive CIs + overall rank association",
                "source_locator": src_locator,
                "manifest_file": manifest_filename,
                "rendered_markdown": prose,
            })

        elif ptype == "ordered_progression_ribbon":
            x_u = col_units.get(p["x_col"]) or "unit unspecified"
            y_u = col_units.get(p["y_col"]) or "unit unspecified"
            st = p["statistical_tests"]
            gap_cnt = int(p.get("singleton_nodes_gapped", 0))
            gap_clause = f" ({gap_cnt} singleton node(s) with $n < 2$ left gapped without CI)" if gap_cnt > 0 else ""
            prose = (
                f"**{pid}** Ordered trajectory of `{p['y_label']}` (unit: `{y_u}`) over `{p['x_label']}` (unit: `{x_u}`, scale: `{p['x_scale']}`; "
                f"$N = {p['n_analyzed']}$; source: `{src_locator}`): connected node means with shaded two-sided 95% $t$-CI ribbon ($n \\ge 2$){gap_clause}; "
                f"Spearman $\\rho = {st['spearman_rho']:.3f}$ ({format_p_value(st['spearman_p'])}; node table in `{manifest_filename}`)."
            )
            records.append({
                "panel_id": pid,
                "panel_type": ptype,
                "population_n": int(p["n_analyzed"]),
                "units": f"x: {x_u}, y: {y_u}",
                "marks_and_intervals": "Mean trajectory + two-sided 95% t-CI ribbon (gapped at n<2)",
                "foregrounded_test_family": primary_family,
                "statistical_test_summary": f"Spearman rho={st['spearman_rho']:.3f} ({format_p_value(st['spearman_p'])})",
                "correction_scope": "Ordered series monotonic rank test",
                "source_locator": src_locator,
                "manifest_file": manifest_filename,
                "rendered_markdown": prose,
            })

        elif ptype == "target_distribution_diagnostic":
            ys = p["y_summary"]
            y_u = p.get("y_unit") or col_units.get(p["y_col"]) or "unit unspecified"
            d_u = p.get("density_unit") or ("1 / (" + y_u + ")" if y_u != "unit unspecified" else "density (inverse response unit)")
            shap_clause = f", Shapiro-Wilk $p = {ys['shapiro_p']:.2e}$" if ys.get("shapiro_p") is not None else ""
            sd_val = f"{ys['sd']:.3g}" if ys.get("sd") is not None else "N/A"
            if ys.get("n", 0) > 0 and ys.get("mean") is not None:
                stats_txt = (
                    f"Mean $\\pm$ SD $= {ys['mean']:.3g} \\pm {sd_val}$, Median $= {ys['median']:.3g}$ "
                    f"(IQR $[{ys['q1']:.3g}, {ys['q3']:.3g}]$, range $[{ys['min']:.3g}, {ys['max']:.3g}]$), skewness $= {ys['skewness']:.2f}${shap_clause}"
                )
            else:
                stats_txt = "No finite observations available"
            prose = (
                f"**{pid}** Zero-baseline probability density histogram ({p.get('hist_bin_count', 0)} bins, area integral $= {p.get('hist_density_integral', 0.0):.2f}$) and Gaussian KDE of `{p['y_label']}` "
                f"($N = {p['n_analyzed']}$; x-axis unit: `{y_u}`, y-axis density unit: `{d_u}`, zero baseline `ylim[0] = 0.0`; source: `{src_locator}`): "
                f"solid vermilion vertical line marks sample Mean and dashed navy line marks Median ({stats_txt}; recorded in `{manifest_filename}`)."
            )
            records.append({
                "panel_id": pid,
                "panel_type": ptype,
                "population_n": int(p["n_analyzed"]),
                "units": f"x: {y_u}, density y: {d_u}",
                "marks_and_intervals": "Zero-baseline probability density histogram + KDE + vertical Mean and Median reference lines",
                "foregrounded_test_family": primary_family,
                "statistical_test_summary": f"Shapiro-Wilk p={ys.get('shapiro_p')}" if ys.get("shapiro_p") is not None else "Descriptive distribution summary",
                "correction_scope": "Univariate normality diagnostic",
                "source_locator": src_locator,
                "manifest_file": manifest_filename,
                "rendered_markdown": prose,
            })

        elif ptype == "normal_qq_diagnostic":
            y_u = col_units.get(p["y_col"]) or "unit unspecified"
            if p.get("qq_available"):
                prose = (
                    f"**{pid}** Normal quantile-quantile (Q-Q) diagnostic of `{p['y_label']}` ($N = {p['n_analyzed']}$; ordered observation unit: `{y_u}` vs dimensionless theoretical standard normal quantiles; source: `{src_locator}`): "
                    f"points show ordered observations and solid line shows normal quantile fit ($r = {p['qq_r']:.4f}$, slope $= {p['qq_slope']:.4g}$; `{manifest_filename}`)."
                )
                stat_q = f"Q-Q correlation r={p['qq_r']:.4f}, Shapiro p={p.get('shapiro_p')}"
            else:
                prose = (
                    f"**{pid}** Normal Q-Q diagnostic of `{p['y_label']}` ($N = {p['n_analyzed']}$; unit: `{y_u}`; source: `{src_locator}`): "
                    f"explicitly marked unavailable (`{p.get('qq_unavailable_reason')}`; requires $N \\ge 3$ with non-zero variance, `{manifest_filename}`)."
                )
                stat_q = f"Unavailable ({p.get('qq_unavailable_reason')})"
            records.append({
                "panel_id": pid,
                "panel_type": ptype,
                "population_n": int(p["n_analyzed"]),
                "units": y_u,
                "marks_and_intervals": "Ordered observations vs theoretical normal quantiles + fit line" if p.get("qq_available") else "Explicit unavailable notice box",
                "foregrounded_test_family": primary_family,
                "statistical_test_summary": stat_q,
                "correction_scope": "Univariate normality diagnostic",
                "source_locator": src_locator,
                "manifest_file": manifest_filename,
                "rendered_markdown": prose,
            })

        elif ptype == "predictor_association_forest":
            tot_p = int(p.get("total_tested_predictors", p.get("displayed_predictor_count", 0)))
            min_pn = int(p.get("paired_n_min", p.get("n_analyzed", 0)))
            max_pn = int(p.get("paired_n_max", p.get("n_analyzed", 0)))
            pn_str = f"N = {max_pn} paired observations per predictor" if min_pn == max_pn else f"paired n = {min_pn}..{max_pn} per predictor (max N = {max_pn})"
            per_n_list = ", ".join(f"{r['feature']} ($n={r['n']}$, $\\rho={r['spearman_rho']:.3f}$, $r={r['pearson_r']:.3f}$)" for r in p.get("predictors", []))
            prose = (
                f"**{pid}** Unadjusted marginal bivariate correlation forest across all {tot_p} predictors against `{p['target_col']}` "
                f"({pn_str}; unit: dimensionless correlation coefficient $[-1, +1]$; source: `{src_locator}`): "
                f"navy circles show Spearman $\\rho$ with two-sided Bonett-Wright 95% CIs and vermilion squares show Pearson $r$ with two-sided Fisher-$z$ 95% CIs relative to dashed $r = 0$. "
                f"Predictor significance stars are Holm-Bonferroni adjusted across the $M = {tot_p}$ predictor family ({per_n_list}; adjusted multivariable HC3 OLS reported separately; `{manifest_filename}`)."
            )
            records.append({
                "panel_id": pid,
                "panel_type": ptype,
                "population_n": max_pn,
                "units": "dimensionless correlation [-1, +1]",
                "marks_and_intervals": "Spearman rho ± Bonett-Wright 95% CI (circles) and Pearson r ± Fisher-z 95% CI (squares)",
                "foregrounded_test_family": primary_family,
                "statistical_test_summary": f"Bivariate Spearman & Pearson tests across {tot_p} predictors",
                "correction_scope": f"Holm-Bonferroni across M = {tot_p} predictors",
                "source_locator": src_locator,
                "manifest_file": manifest_filename,
                "rendered_markdown": prose,
            })

        elif ptype == "adjusted_hc3_coefficient_forest":
            terms = p.get("adjusted_terms", [])
            prose = (
                f"**{pid}** Adjusted multivariable OLS standardized effect forest for `{p['target_col']}` across {len(terms)} predictors "
                f"($N = {p['n_analyzed']}$ complete cases, model $R^2 = {p.get('r_squared', 0.0):.4f}$; unit: dimensionless SD units $\\hat{{\\beta}}_{{\\text{{std}}}}$; source: `{src_locator}`): "
                f"points and horizontal intervals represent partial standardized slopes $\\pm$ two-sided 95% HC3 heteroskedasticity-robust $t$-CIs relative to $\\beta_{{\\text{{std}}}} = 0$ (`{manifest_filename}`)."
            )
            records.append({
                "panel_id": pid,
                "panel_type": ptype,
                "population_n": int(p["n_analyzed"]),
                "units": "dimensionless standardized slope (SD units)",
                "marks_and_intervals": "Standardized partial OLS slope ± two-sided 95% HC3 robust t-CI",
                "foregrounded_test_family": "parametric_normal_theory",
                "statistical_test_summary": f"Column-scaled SVD OLS with HC3 robust t-tests (R²={p.get('r_squared', 0.0):.4f})",
                "correction_scope": "Multivariable partial effects conditional on all predictors",
                "source_locator": src_locator,
                "manifest_file": manifest_filename,
                "rendered_markdown": prose,
            })

        elif ptype == "cleveland_dot_ci":
            y_u = col_units.get(p["x_col"]) or "unit unspecified"
            prose = (
                f"**{pid}** Sorted horizontal Cleveland dot-and-interval comparison of `{p['y_label']}` (unit: `{y_u}`) across {len(p['group_summaries'])} categories "
                f"($N = {p['n_analyzed']}$; source: `{src_locator}`): filled circles and horizontal bars denote category Mean $\\pm$ two-sided 95% $t$-CI ($n \\ge 2$), open diamonds denote category Medians, and y-axis labels report exact per-category $n$ (`{manifest_filename}`)."
            )
            records.append({
                "panel_id": pid,
                "panel_type": ptype,
                "population_n": int(p["n_analyzed"]),
                "units": y_u,
                "marks_and_intervals": "Category Mean ± two-sided 95% t-CI (circles) + Median (open diamonds)",
                "foregrounded_test_family": primary_family,
                "statistical_test_summary": "Multi-category omnibus & pairwise comparison",
                "correction_scope": "Holm-Bonferroni across pairwise comparisons",
                "source_locator": src_locator,
                "manifest_file": manifest_filename,
                "rendered_markdown": prose,
            })

        elif ptype == "correlation_heatmap":
            cb = p["colorbar"]
            cols_cnt = len(p.get("columns", []))
            fam_h = int(p.get("holm_family_size", 0))
            prose = (
                f"**{pid}** Pooled {cols_cnt}×{cols_cnt} `{p['corr_method']}` correlation matrix across complete observations "
                f"($N = {p['n_analyzed']}$; display: `{p.get('display_mode', 'full_square')}`; unit: dimensionless correlation $[-1.00, +1.00]$; source: `{src_locator}`): "
                f"diverging `PuOr` colormap strictly anchored at $[{cb['vmin']:.2f}, {cb['vmax']:.2f}]$ with WCAG luminance-contrasted cell text (min contrast ratio $= {p.get('min_cell_text_wcag_contrast')}:1$); "
                f"Holm-Bonferroni adjusted $p$-values across all $M = {fam_h}$ off-diagonal pairs are stored in `{manifest_filename}` (note: pooled correlations reflect overall sample variation rather than within-group partial correlations)."
            )
            records.append({
                "panel_id": pid,
                "panel_type": ptype,
                "population_n": int(p["n_analyzed"]),
                "units": "dimensionless correlation [-1.00, +1.00]",
                "marks_and_intervals": "Symmetric [-1, +1] PuOr color matrix + luminance-contrasted direct cell values",
                "foregrounded_test_family": primary_family,
                "statistical_test_summary": f"Pooled {p['corr_method']} correlation tests across {fam_h} pairs",
                "correction_scope": f"Holm-Bonferroni across M = {fam_h} off-diagonal pairs",
                "source_locator": src_locator,
                "manifest_file": manifest_filename,
                "rendered_markdown": prose,
            })

        elif ptype == "cleveland_category_counts":
            prose = (
                f"**{pid}** Zero-baseline horizontal category frequency & proportion chart for `{p['x_label']}` "
                f"($N = {p['n_analyzed']}$; unit: observation count & percentage, zero baseline `xlim[0] = 0.0`; source: `{src_locator}`; `{manifest_filename}`)."
            )
            records.append({
                "panel_id": pid,
                "panel_type": ptype,
                "population_n": int(p["n_analyzed"]),
                "units": "count (observations) and percentage (%)",
                "marks_and_intervals": "Zero-baseline horizontal count bars + exact n (%) labels",
                "foregrounded_test_family": "descriptive_counts",
                "statistical_test_summary": "Exact census of non-missing categorical records",
                "correction_scope": "Descriptive frequency distribution",
                "source_locator": src_locator,
                "manifest_file": manifest_filename,
                "rendered_markdown": prose,
            })

    return records


def build_self_contained_caption(
    audit_report: dict[str, Any],
    decision: dict[str, Any],
    manifest: dict[str, Any],
    panel_records: list[dict[str, Any]] | None = None,
) -> str:
    """Render concise, self-contained publication figure caption from structured per-panel records."""
    recs = panel_records if panel_records is not None else build_per_panel_caption_records(audit_report, decision, manifest)
    n_raw = audit_report["shape_raw"]["rows"]
    n_clean = audit_report["shape_cleaned"]["rows"]
    prov = audit_report["provenance"]
    src_name = Path(prov["source_path"]).name
    tbl_clause = f" (SQLite relation `{prov['selected_table']}`, grain `{prov.get('row_grain', 'rows')}`)" if prov.get("selected_table") else ""
    preset_mm = JOURNAL_PRESETS[manifest["journal_preset"]]["width_mm"]
    manifest_filename = Path(manifest["exported_files"]["manifest"]).name

    lines: list[str] = [
        "# 发表级独立图注与统计说明 (Publication Figure Caption & Per-Panel Evidence Record)",
        "",
        f"**图题 (Figure Title)**: {manifest['figure_title']}",
        f"**对应清单 (Manifest Sidecar)**: `{manifest_filename}`",
        "",
        "## 1. 逐面板独立图注 (Per-Panel Self-Contained Descriptions)",
        "",
    ]
    for r in recs:
        lines.append(f"### Panel {r['panel_id']}")
        lines.append(f"- {r['rendered_markdown']}")
        lines.append(f"- **证据定位 (Panel Evidence Locator)**: source `{r['source_locator']}`, manifest `{r['manifest_file']}`.")
        lines.append("")

    lines.extend([
        "## 2. 统计区间、色盲无障碍调色板与物理栏宽导出规格 (Intervals, Adapted Palette & Export Specs)",
        "",
        f"- **数据来源与样本口径**: 源文件 `{src_name}`{tbl_clause}，原始记录数 $N_{{\\text{{raw}}}} = {n_raw}$，清洗后有效行数 $N_{{\\text{{clean}}}} = {n_clean}$（去重策略：`{audit_report['dedup_policy']}`）。",
        "- **误差线与置信带精确定义**: 分组/分层点区间统一采用样本均值双侧 95% $t$ 置信区间（$\\bar{x} \\pm t_{0.975, n-1}\\cdot\\text{SEM}$；单样本 $n < 2$ 或零方差节点不绘制未定义区间棒）；箱线图展示中位数、IQR $[Q_1, Q_3]$ 与 $1.5\\times\\text{IQR}$ 须线；标准化轮廓图采用全体有效样本合并标准差 $s_{\\text{pooled}}$ 与逐点 95% $t$-CI；双变量 OLS 阴影带为条件均值 $E[Y|X]$ 的 95% 置信带；相关森林图采用 Bonett-Wright（Spearman $\\rho$）与 Fisher-$z$（Pearson $r$）95% 置信区间（注：行级置信区间均以观测独立性假设为条件）。",
        "- **多重比较校正范围**: `*` $p_{\\text{adj}} < 0.05$, `**` $p_{\\text{adj}} < 0.01$, `***` $p_{\\text{adj}} < 0.001$, `ns` $p_{\\text{adj}} \\ge 0.05$（均经有效检验集上的 Holm-Bonferroni 逐步校正，显式区分跨特征总体族、特征内两两族与自变量相关族）。",
        "- **改编高亮度差色盲安全调色板 (Adapted Luminance-Separated Palette)**: 离散类别采用经 CIE $L^*a^*b^*$ 亮度阶梯重校准的 Okabe-Ito 启发式改编调色板（`#0A2642`, `#B34700`, `#47B0E0`, `#EDD050`，前 4 色两两灰度亮度差 $\\min \\Delta L^* = 15.96$，前 3 色 $\\min \\Delta L^* = 23.48$），并同时绑定几何标记形状（`o, s, ^, D`）与描边对比。",
        f"- **固定期刊物理栏宽导出**: 锁定 `{manifest['journal_preset']}` 画布宽度 `{preset_mm:.1f} mm`（`constrained` 版式 + 渲染器像素包围盒防重叠校验，无改变物理宽度的紧裁切），实测最小字号 `{manifest['font_audit']['actual_min_rendered_fontsize_pt']} pt`（$\\ge 7.0\\text{{ pt}}$），同步输出嵌入 TrueType 字体流 `PDF`、保留 `<text>` 与语义 `id` 的 `SVG` 及 `350 DPI` `PNG`。",
    ])

    if audit_report.get("variant_verification"):
        vv = audit_report["variant_verification"]
        lines.extend([
            "",
            "## 3. 源数据有序记录版本核验 (Source-Ordered Record Variant Proof)",
            "",
            f"- **判定版本**: `{vv['detected_variant']}`（行号约定：{vv['row_numbering_convention']}；第 35 行匹配 Bezdek：`{vv['row_35_matches_bezdek_4_9_3_1_1_5_0_2']}`，第 38 行匹配 Bezdek：`{vv['row_38_matches_bezdek_4_9_3_6_1_4_0_1']}`）。",
        ])

    if audit_report.get("anomalies"):
        lines.extend(["", "## 4. 数据质量、重复簇与异常透明披露 (Data Anomalies & Duplicate Grain)", ""])
        for anom in audit_report["anomalies"]:
            lines.append(f"- **`{anom['type']}`**: {anom['handling_rule']}")

    if manifest.get("plotted_label_lookup"):
        shortened = {k: v for k, v in manifest["plotted_label_lookup"].items() if k != v}
        if shortened:
            lines.extend(["", "## 5. 图面简称/缩略标签与源字段可逆映射表 (Reversible Plotted Label Map)", ""])
            for short_k, full_v in shortened.items():
                lines.append(f"- `{short_k}` $\\rightarrow$ `{full_v}`")

    if manifest.get("cjk_alias_mapping"):
        lines.extend(["", "## 6. 容器字体缺失字形安全回退映射表 (Glyph Fallback Label Mapping)", ""])
        for orig, alias in manifest["cjk_alias_mapping"].items():
            lines.append(f"- `{alias}` $\\leftrightarrow$ `{orig}`")

    return "\n".join(lines) + "\n"


def render_visual_contact_sheet(png_paths: list[Path], out_sheet_path: Path) -> dict[str, Any]:
    """Build a 3-column human/agent review contact sheet (Original / CIE L* Grayscale / Deuteranopia Simulation)."""
    valid_pngs = [p for p in png_paths if p.is_file()]
    if not valid_pngs:
        return {"generated": False, "reason": "no_png_files"}

    deut_mat = np.array([
        [0.367322, 0.860646, -0.227968],
        [0.280085, 0.672501, 0.047413],
        [-0.011820, 0.042940, 0.968881],
    ], dtype=float)

    col_w = 560
    pad = 16
    header_h = 34
    rendered_rows: list[tuple[str, Image.Image, Image.Image, Image.Image]] = []

    for p in valid_pngs:
        with Image.open(p) as im:
            rgb_im = im.convert("RGB")
            w0, h0 = rgb_im.size
            new_h = max(80, int(round(h0 * (col_w / max(1, w0)))))
            orig_thumb = rgb_im.resize((col_w, new_h), Image.Resampling.LANCZOS)

        arr = np.asarray(orig_thumb, dtype=np.float32) / 255.0
        lin = np.where(arr <= 0.04045, arr / 12.92, ((arr + 0.055) / 1.055) ** 2.4)

        # Luminance grayscale preview
        y_lum = 0.2126 * lin[:, :, 0] + 0.7152 * lin[:, :, 1] + 0.0722 * lin[:, :, 2]
        gray_srgb = np.where(y_lum <= 0.0031308, 12.92 * y_lum, 1.055 * (np.clip(y_lum, 0.0, 1.0) ** (1.0 / 2.4)) - 0.055)
        gray_u8 = np.clip(np.round(gray_srgb * 255.0), 0, 255).astype(np.uint8)
        gray_thumb = Image.fromarray(np.stack([gray_u8, gray_u8, gray_u8], axis=2), mode="RGB")

        # Deuteranopia simulation preview
        deut_lin = np.clip(lin @ deut_mat.T, 0.0, 1.0)
        deut_srgb = np.where(deut_lin <= 0.0031308, 12.92 * deut_lin, 1.055 * (deut_lin ** (1.0 / 2.4)) - 0.055)
        deut_u8 = np.clip(np.round(deut_srgb * 255.0), 0, 255).astype(np.uint8)
        deut_thumb = Image.fromarray(deut_u8, mode="RGB")

        rendered_rows.append((p.name, orig_thumb, gray_thumb, deut_thumb))

    total_w = pad * 4 + col_w * 3
    total_h = pad + sum(header_h + r[1].size[1] + pad for r in rendered_rows)
    sheet = Image.new("RGB", (total_w, total_h), color=(248, 250, 252))

    # Use matplotlib briefly to render crisp header labels onto the contact sheet or paste directly
    y_cur = pad
    for fname, im_o, im_g, im_d in rendered_rows:
        y_img = y_cur + header_h
        sheet.paste(im_o, (pad, y_img))
        sheet.paste(im_g, (pad * 2 + col_w, y_img))
        sheet.paste(im_d, (pad * 3 + col_w * 2, y_img))
        y_cur = y_img + im_o.size[1] + pad

    out_sheet_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_sheet_path, format="PNG", dpi=(150, 150))
    return {
        "generated": True,
        "contact_sheet_path": str(out_sheet_path),
        "figures_included": [r[0] for r in rendered_rows],
        "columns": ["original_rgb", "cie_luminance_grayscale", "deuteranopia_simulation"],
        "dimensions_px": [total_w, total_h],
    }


def sidecar_paths_for_stem(out_dir: Path, figure_stem: str = "figure_main") -> dict[str, Path]:
    if figure_stem == "figure_main":
        return {
            "pdf": out_dir / "figure_main.pdf",
            "svg": out_dir / "figure_main.svg",
            "png": out_dir / "figure_main.png",
            "reproduce_script": out_dir / "plot_reproduce.py",
            "caption_markdown": out_dir / "figure_caption.md",
            "manifest": out_dir / "plot_manifest.json",
            "audit_json": out_dir / "figure_audit.json",
        }
    return {
        "pdf": out_dir / f"{figure_stem}.pdf",
        "svg": out_dir / f"{figure_stem}.svg",
        "png": out_dir / f"{figure_stem}.png",
        "reproduce_script": out_dir / f"{figure_stem}_reproduce.py",
        "caption_markdown": out_dir / f"{figure_stem}_caption.md",
        "manifest": out_dir / f"{figure_stem}_manifest.json",
        "audit_json": out_dir / f"{figure_stem}_audit.json",
    }


def render_publication_figure(
    df: pd.DataFrame,
    audit_report: dict[str, Any],
    decision: dict[str, Any],
    out_dir: Path,
    figure_stem: str = "figure_main",
    custom_title: str | None = None,
) -> dict[str, Any]:
    """Render fixed-column-width publication multi-format figure + per-panel caption + SHA-verified script."""
    chart_kind = decision.get("recommended_chart", "")
    if chart_kind not in SUPPORTED_CHART_TYPES:
        raise ValueError(f"Unsupported chart_type '{chart_kind}'. Supported: {sorted(SUPPORTED_CHART_TYPES)}")

    preset_name = decision.get("journal_preset", "double_col")
    if preset_name not in JOURNAL_PRESETS:
        preset_name = "double_col"
    preset = JOURNAL_PRESETS[preset_name]
    col_labels = {cp["name"]: cp["display_label"] for cp in audit_report["columns"]}
    col_units = {cp["name"]: cp["unit"] for cp in audit_report["columns"]}

    (
        font_info,
        panels_manifest,
        alias_reg,
        plotted_label_lookup,
        used_colors,
        actual_min_pt,
        fig_title,
        layout_audit,
    ) = _render_kernel_figure(
        df=df,
        col_labels=col_labels,
        col_units=col_units,
        role_summary=audit_report["role_summary"],
        decision=decision,
        out_dir=out_dir,
        figure_stem=figure_stem,
        custom_title=custom_title,
    )

    paths = sidecar_paths_for_stem(out_dir, figure_stem)
    manifest: dict[str, Any] = {
        "manifest_version": "5.0",
        "figure_stem": figure_stem,
        "figure_title": fig_title,
        "custom_title": custom_title,
        "recommended_chart": chart_kind,
        "required_features": decision.get("required_features", []),
        "journal_preset": preset_name,
        "target_width_mm": preset["width_mm"],
        "target_dpi": int(preset["dpi"]),
        "runtime_versions": _kernel_runtime_versions(),
        "font_audit": font_info,
        "renderer_layout_audit": layout_audit,
        "actual_min_rendered_fontsize_pt": round(actual_min_pt, 2),
        "cjk_alias_mapping": alias_reg,
        "plotted_label_lookup": plotted_label_lookup,
        "palette_name": "adapted_luminance_separated_okabe_ito_inspired",
        "palette_colors_used": used_colors,
        "redundant_channels_bound": ["color_hex", "marker_shape", "dark_stroke_outline"],
        "exported_files": {
            "pdf": str(paths["pdf"]),
            "svg": str(paths["svg"]),
            "png": str(paths["png"]),
            "reproduce_script": str(paths["reproduce_script"]),
            "caption_markdown": str(paths["caption_markdown"]),
            "manifest": str(paths["manifest"]),
        },
        "export_digests_sha256": {
            "pdf": hashlib.sha256(paths["pdf"].read_bytes()).hexdigest(),
            "svg": hashlib.sha256(paths["svg"].read_bytes()).hexdigest(),
            "png": hashlib.sha256(paths["png"].read_bytes()).hexdigest(),
        },
        "source_provenance": {
            "source_path": audit_report["provenance"]["source_path"],
            "source_sha256": audit_report["provenance"]["source_sha256"],
            "selected_table": audit_report["provenance"].get("selected_table"),
            "referenced_tables": audit_report["provenance"].get("referenced_tables", []),
            "row_grain": audit_report["provenance"].get("row_grain"),
            "executed_sql": audit_report["provenance"].get("executed_sql"),
            "dictionary_files": [str(k) for k in (audit_report["provenance"].get("column_dictionary") or {}).keys()],
            "dedup_policy": audit_report["dedup_policy"],
        },
        "panels": panels_manifest,
    }

    caption_records = build_per_panel_caption_records(audit_report, decision, manifest)
    manifest["caption_panel_records"] = caption_records

    caption_md = build_self_contained_caption(audit_report, decision, manifest, panel_records=caption_records)
    paths["caption_markdown"].write_text(caption_md, encoding="utf-8")

    repro_code = generate_standalone_reproduce_script(
        audit_report, decision, figure_stem=figure_stem, custom_title=custom_title
    )
    paths["reproduce_script"].write_text(repro_code, encoding="utf-8")
    manifest["export_digests_sha256"]["caption_markdown"] = hashlib.sha256(paths["caption_markdown"].read_bytes()).hexdigest()
    manifest["export_digests_sha256"]["reproduce_script"] = hashlib.sha256(paths["reproduce_script"].read_bytes()).hexdigest()

    atomic_write_json(paths["manifest"], manifest)
    return sanitize_for_strict_json(manifest)


def main() -> int:
    ap = argparse.ArgumentParser(description="Render publication-ready scientific figures, caption & reproduction script v5")
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--table", type=str, default=None)
    ap.add_argument("--sql", type=str, default=None)
    ap.add_argument("--dict-file", type=Path, action="append", default=[])
    ap.add_argument("--units-json", type=str, default=None)
    ap.add_argument("--decision", type=Path, default=None)
    ap.add_argument("--intent", default="auto")
    ap.add_argument("--prompt", default="")
    ap.add_argument("--x", default=None)
    ap.add_argument("--y", default=None)
    ap.add_argument("--group", default=None)
    ap.add_argument("--facets", default=None)
    ap.add_argument("--chart-type", default=None)
    ap.add_argument("--journal-preset", choices=["single_col", "one_half_col", "double_col"], default="double_col")
    ap.add_argument("--dedup-policy", choices=["preserve_and_flag", "drop_exact", "drop_feature_duplicates"], default="preserve_and_flag")
    ap.add_argument("--figure-stem", default="figure_main")
    ap.add_argument("--title", default=None)
    ap.add_argument("--out-dir", type=Path, required=True)
    args = ap.parse_args()

    if args.decision is not None and not args.decision.is_file():
        raise FileNotFoundError(f"Explicitly supplied --decision file does not exist: {args.decision}")

    units_map = json.loads(args.units_json) if args.units_json else None
    raw_df, prov = load_scientific_dataset(
        args.data, table=args.table, sql=args.sql, dict_paths=args.dict_file, explicit_units=units_map
    )
    clean_df, audit_rep, pre_dedup_df = profile_and_clean_dataframe_with_pre_dedup(
        raw_df, prov, dedup_policy=args.dedup_policy
    )

    if args.decision is not None:
        decision = json.loads(args.decision.read_text(encoding="utf-8"))
    else:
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

    manifest = render_publication_figure(
        clean_df,
        audit_rep,
        decision,
        out_dir=args.out_dir,
        figure_stem=args.figure_stem,
        custom_title=args.title,
    )
    print(json.dumps({
        "status": "rendered",
        "figure_stem": args.figure_stem,
        "recommended_chart": manifest["recommended_chart"],
        "renderer_layout_passed": manifest["renderer_layout_audit"]["passed"],
        "exported_files": manifest["exported_files"],
        "panel_count": len(manifest["panels"]),
        "actual_min_rendered_fontsize_pt": manifest["actual_min_rendered_fontsize_pt"],
    }, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
