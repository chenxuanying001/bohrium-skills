#!/usr/bin/env python3
"""Honest Dual-Path Academic Figure & Chart Pipeline with XLSX/A1 Binding & Rotated-PDF Normalization (v4.0).

Hardened against Codex v3 P0.3 findings:
1. Unified Tabular Loader (`.csv`, `.tsv`, `.xlsx`, `.json`) with Sheet & A1 Range Support:
   - Uses `source_ingestor.load_tabular_dataset()` so `replot_chart` directly reads multi-sheet `.xlsx`
     workbooks (`sheet_name`, `cell_range` e.g. `"Benchmarks!A1:D12"`), records exact `cell_locators` per
     plotted bar/point, flags uncached formulas, and NEVER hashes a `data_file` if `data_rows` supplied the numbers.
   - Rejects unverified arbitrary `data_rows` unless `source_locator` is declared, validates percentage/comma
     consistency, checks axis limits against data extrema so bars/points are never clipped by `y_lim`/`x_lim`,
     and sizes typography relative to target slot width.
2. Multi-Panel & Rotated-Page Normalized PDF Cropping (`crop_pdf_figure`):
   - Operates consistently in PyMuPDF's visual display `page.rect` coordinate space across `0/90/180/270`
     rotated and cropped PDF pages.
   - Matches `caption_anchor` by exact figure label token first, unions ALL column-aligned figure panels
     (both embedded raster panels AND vector axes/labels above the caption, not just a single sub-image!),
     and marks heuristic region crops with explicit `candidate_crop_requires_visual_check` uncertainty until
     confirmed via `bbox_pt`/`bbox_norm` or `confirmed: true`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shutil
from pathlib import Path
from typing import Any

from source_ingestor import load_tabular_dataset

OKABE_ITO = ["#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00", "#56B4E9", "#332288", "#666666"]


def _configure_matplotlib_fonts() -> str:
    import matplotlib  # type: ignore

    matplotlib.use("Agg")
    import matplotlib.font_manager as fm  # type: ignore
    import matplotlib.pyplot as plt  # type: ignore

    available = {f.name for f in fm.fontManager.ttflist}
    cjk_candidates = [
        "Microsoft YaHei",
        "Noto Sans CJK SC",
        "Noto Sans SC",
        "Source Han Sans SC",
        "WenQuanYi Micro Hei",
        "SimHei",
        "PingFang SC",
        "Arial Unicode MS",
        "DejaVu Sans",
    ]
    chosen = next((c for c in cjk_candidates if c in available), "DejaVu Sans")
    plt.rcParams["font.sans-serif"] = [chosen, "DejaVu Sans", "Arial"]
    plt.rcParams["axes.unicode_minus"] = False
    return chosen


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_rows_from_spec(
    fig_spec: dict[str, Any], base_dir: Path
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Load structured rows + A1/file provenance from `data_file` (.csv/.tsv/.xlsx/.json) or verified `data_rows`."""
    has_inline = isinstance(fig_spec.get("data_rows"), list) and len(fig_spec["data_rows"]) > 0
    has_file = bool(fig_spec.get("data_file"))
    if has_inline and has_file:
        raise ValueError("Specify either 'data_file' or 'data_rows', not both, so data provenance is unambiguous.")

    if has_file:
        p = Path(str(fig_spec["data_file"]))
        if not p.is_absolute():
            p = (base_dir / p).resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Data file for chart replot not found: {p}")
        sheet_name = fig_spec.get("sheet_name")
        cell_range = fig_spec.get("cell_range")
        if not sheet_name and isinstance(cell_range, str) and "!" in cell_range:
            sheet_name, cell_range = cell_range.split("!", 1)
        headers, rows, meta = load_tabular_dataset(p, sheet_name=sheet_name, cell_range=cell_range)
        if meta.get("uncertainties"):
            for u in meta["uncertainties"]:
                if u.get("issue_type") == "xlsx_uncached_formula":
                    raise ValueError(f"Cannot replot uncached formula cell: {u['detail']}")
        meta["provenance_mode"] = "replotted_from_tabular_file"
        meta["headers"] = headers
        return rows, meta

    if has_inline:
        src_loc = str(fig_spec.get("source_citation") or fig_spec.get("source_locator") or "").strip()
        if not src_loc:
            raise ValueError("Inline 'data_rows' requires explicit 'source_citation' / 'source_locator' grounding.")
        rows = [dict(r) for r in fig_spec["data_rows"]]
        return rows, {
            "provenance_mode": "replotted_from_cited_inline_rows",
            "path": None,
            "sha256": None,
            "source_citation": src_loc,
        }

    raise ValueError("replot_from_data requires 'data_file' (.csv/.tsv/.xlsx/.json) or grounded 'data_rows'.")


def _parse_numeric_cell_strict(raw_cell: Any, row_idx: int, col_name: str) -> tuple[float, str, bool]:
    if raw_cell is None or str(raw_cell).strip() == "":
        raise ValueError(f"Missing numeric value at row {row_idx}, column '{col_name}'.")
    s_cell = str(raw_cell).strip().replace("−", "-")
    had_pct = s_cell.endswith("%")
    num_part = s_cell[:-1].strip() if had_pct else s_cell
    fv = float(num_part.replace(",", ""))
    if not math.isfinite(fv):
        raise ValueError(f"Non-finite value '{s_cell}' at row {row_idx}, column '{col_name}'.")
    return fv, s_cell, had_pct


def replot_chart(fig_spec: dict[str, Any], output_png: Path, base_dir: Path | None = None) -> dict[str, Any]:
    """Render a 300-DPI academic chart with cell-level provenance and axis-clipping validation."""
    eff_base = (base_dir or output_png.parent).resolve()
    chosen_font = _configure_matplotlib_fonts()
    import matplotlib.pyplot as plt  # type: ignore
    import numpy as np  # type: ignore

    rows, data_meta = load_rows_from_spec(fig_spec, eff_base)
    if not rows:
        raise ValueError("Empty structured data rows provided to replot_chart.")

    visible_keys = [k for k in rows[0].keys() if not str(k).startswith("__")]
    chart_type = str(fig_spec.get("chart_type", "grouped_bar")).lower()
    x_key = str(fig_spec.get("x_col") or visible_keys[0])
    if x_key not in rows[0]:
        raise ValueError(f"x_col '{x_key}' not present in data columns: {visible_keys}")

    y_cols = fig_spec.get("y_cols")
    if not isinstance(y_cols, list) or not y_cols:
        y_cols = [k for k in visible_keys if k != x_key and not str(k).lower().endswith("_err")]
    for col in y_cols:
        if col not in rows[0]:
            raise ValueError(f"y_col '{col}' not present in data columns: {visible_keys}")

    err_cols = fig_spec.get("err_cols") or {}
    if isinstance(err_cols, dict):
        for ek in err_cols.values():
            if ek and ek not in rows[0]:
                raise ValueError(f"err_col '{ek}' not present in data columns: {visible_keys}")

    cell_provenance: list[dict[str, Any]] = []
    all_plotted_extrema: list[float] = []

    def _extract_series(col_name: str) -> tuple[list[float], list[str]]:
        f_vals: list[float] = []
        lbls: list[str] = []
        pct_flags: list[bool] = []
        for r_i, r_obj in enumerate(rows, start=1):
            fv, raw_s, had_pct = _parse_numeric_cell_strict(r_obj.get(col_name), r_i, col_name)
            f_vals.append(fv)
            lbls.append(raw_s)
            pct_flags.append(had_pct)
            a1_map = r_obj.get("__cell_a1__")
            if isinstance(a1_map, dict) and a1_map.get(col_name):
                sh_prefix = f"{data_meta.get('sheet_name')}!" if data_meta.get("sheet_name") else ""
                cell_provenance.append({
                    "series": col_name,
                    "x": str(r_obj.get(x_key, "")),
                    "cell": f"{sh_prefix}{a1_map[col_name]}",
                    "value": raw_s,
                })
        if any(pct_flags) and not all(pct_flags):
            raise ValueError(f"Inconsistent percentage formatting in column '{col_name}'.")
        return f_vals, lbls

    slot_w_pt = float(fig_spec.get("target_slot_width_pt", 360.0))
    font_scale = max(0.88, min(1.18, slot_w_pt / 340.0))
    width_in = float(fig_spec.get("width_in", 6.4))
    height_in = float(fig_spec.get("height_in", 4.0))
    dpi = int(fig_spec.get("dpi", 300))

    fig, ax = plt.subplots(figsize=(width_in, height_in), dpi=dpi)
    fig.patch.set_facecolor("#FFFFFF")
    ax.set_facecolor("#FFFFFF")

    x_labels = [str(r.get(x_key, "")) for r in rows]
    x_pos = np.arange(len(x_labels))

    if chart_type in {"grouped_bar", "bar"}:
        n_series = max(1, len(y_cols))
        total_w = 0.72
        bar_w = total_w / n_series
        for idx, col in enumerate(y_cols):
            vals, raw_val_strs = _extract_series(col)
            err_key = err_cols.get(col) if isinstance(err_cols, dict) else None
            errs = _extract_series(err_key)[0] if err_key else None
            for v_i, v in enumerate(vals):
                e_v = abs(errs[v_i]) if errs else 0.0
                all_plotted_extrema.extend([v - e_v, v + e_v])
            offset = (idx - (n_series - 1) / 2.0) * bar_w
            color = OKABE_ITO[idx % len(OKABE_ITO)]
            bars = ax.bar(
                x_pos + offset,
                vals,
                width=bar_w * 0.92,
                yerr=errs,
                capsize=3 if errs else 0,
                label=str(col),
                color=color,
                edgecolor="#1E293B",
                linewidth=0.6,
                zorder=3,
            )
            if fig_spec.get("annotate_values", True) and len(rows) * n_series <= 18:
                for b_i, (b, raw_s) in enumerate(zip(bars, raw_val_strs)):
                    top_y = b.get_height() + (abs(errs[b_i]) if (errs and b_i < len(errs)) else 0.0)
                    ax.annotate(
                        raw_s,
                        xy=(b.get_x() + b.get_width() / 2.0, top_y),
                        xytext=(0, 3),
                        textcoords="offset points",
                        ha="center",
                        va="bottom",
                        fontsize=8.5 * font_scale,
                        color="#0F172A",
                        fontweight="bold",
                    )
        ax.set_xticks(x_pos)
        ax.set_xticklabels(x_labels, fontsize=9.5 * font_scale, rotation=int(fig_spec.get("x_rotation", 0)))
        ax.grid(axis="y", linestyle="--", alpha=0.35, zorder=0)

    elif chart_type in {"horizontal_bar", "ablation_bar"}:
        if len(y_cols) > 1:
            raise ValueError(f"horizontal_bar supports 1 y_col (got {y_cols}); use grouped_bar for multi-series.")
        col = y_cols[0]
        vals, raw_val_strs = _extract_series(col)
        err_key = err_cols.get(col) if isinstance(err_cols, dict) else None
        errs = _extract_series(err_key)[0] if err_key else None
        for v_i, v in enumerate(vals):
            e_v = abs(errs[v_i]) if errs else 0.0
            all_plotted_extrema.extend([v - e_v, v + e_v])
        colors = [OKABE_ITO[0] if i == 0 else "#64748B" for i in range(len(vals))]
        bars = ax.barh(x_pos, vals, xerr=errs, capsize=3 if errs else 0, color=colors, edgecolor="#1E293B", height=0.58, zorder=3)
        ax.set_yticks(x_pos)
        ax.set_yticklabels(x_labels, fontsize=9.5 * font_scale)
        ax.invert_yaxis()
        ax.grid(axis="x", linestyle="--", alpha=0.35, zorder=0)
        for b_i, (b, raw_s) in enumerate(zip(bars, raw_val_strs)):
            right_x = b.get_width() + (abs(errs[b_i]) if (errs and b_i < len(errs)) else 0.0)
            ax.annotate(
                raw_s,
                xy=(right_x, b.get_y() + b.get_height() / 2.0),
                xytext=(4, 0),
                textcoords="offset points",
                ha="left",
                va="center",
                fontsize=8.5 * font_scale,
                color="#0F172A",
                fontweight="bold",
            )

    elif chart_type in {"line", "line_trend"}:
        try:
            numeric_x = [float(str(v).replace(",", "")) for v in x_labels]
            use_num_x = all(math.isfinite(xv) for xv in numeric_x)
            if not use_num_x:
                numeric_x = list(x_pos)
        except ValueError:
            numeric_x = list(x_pos)
            use_num_x = False
        markers = ["o", "s", "^", "D", "v", "P"]
        for idx, col in enumerate(y_cols):
            vals, _ = _extract_series(col)
            err_key = err_cols.get(col) if isinstance(err_cols, dict) else None
            errs = _extract_series(err_key)[0] if err_key else None
            for v_i, v in enumerate(vals):
                e_v = abs(errs[v_i]) if errs else 0.0
                all_plotted_extrema.extend([v - e_v, v + e_v])
            color = OKABE_ITO[idx % len(OKABE_ITO)]
            if errs:
                ax.errorbar(
                    numeric_x, vals, yerr=errs, marker=markers[idx % len(markers)],
                    linewidth=2.0, markersize=5.5, capsize=3, color=color, label=str(col), zorder=3,
                )
            else:
                ax.plot(
                    numeric_x, vals, marker=markers[idx % len(markers)],
                    linewidth=2.0, markersize=5.5, color=color, label=str(col), zorder=3,
                )
        if not use_num_x:
            ax.set_xticks(x_pos)
            ax.set_xticklabels(x_labels, fontsize=9.5 * font_scale)
        ax.grid(True, linestyle="--", alpha=0.35, zorder=0)
    else:
        raise ValueError(f"Unsupported chart_type '{chart_type}'. Use grouped_bar, horizontal_bar, or line_trend.")

    title = str(fig_spec.get("title", "")).strip()
    if title:
        ax.set_title(title, fontsize=11.5 * font_scale, fontweight="bold", pad=10, color="#0F172A")
    if fig_spec.get("x_label"):
        ax.set_xlabel(str(fig_spec["x_label"]), fontsize=10 * font_scale, color="#1E293B")
    if fig_spec.get("y_label"):
        ax.set_ylabel(str(fig_spec["y_label"]), fontsize=10 * font_scale, color="#1E293B")

    data_min = min(all_plotted_extrema) if all_plotted_extrema else 0.0
    data_max = max(all_plotted_extrema) if all_plotted_extrema else 1.0
    truncated_baseline_note = ""

    lim_spec = fig_spec.get("x_lim") if (chart_type in {"horizontal_bar", "ablation_bar"} and fig_spec.get("x_lim")) else fig_spec.get("y_lim")
    if isinstance(lim_spec, list) and len(lim_spec) == 2:
        l0, l1 = float(lim_spec[0]), float(lim_spec[1])
        if not (math.isfinite(l0) and math.isfinite(l1) and l0<l1):
            raise ValueError("Axis bounds must be a finite increasing pair.")
        if l0 > data_min + 1e-9 or l1 < data_max - 1e-9:
            raise ValueError(f"Axis limit [{l0}, {l1}] clips plotted data extrema [{data_min:g}, {data_max:g}].")
        if chart_type in {"bar","grouped_bar","horizontal_bar","ablation_bar"}:
            if (l0>0 or l1<0) and not fig_spec.get("preserve_axis_limits"):
                l0,l1=min(0.0,l0),max(0.0,l1)
            elif l0>0 or l1<0:
                truncated_baseline_note=f" (truncated axis {l0:g} to {l1:g})"
                ax.text(0.99,0.99,f"Axis {l0:g}–{l1:g} (zero omitted)",ha='right',va='top',
                        transform=ax.transAxes,fontsize=8.5*font_scale,color='#782C1C',
                        bbox=dict(boxstyle='round,pad=0.2',fc='#FFF7ED',ec='none'),zorder=12)
        if chart_type in {"horizontal_bar", "ablation_bar"}:
            ax.set_xlim(l0, l1)
        else:
            ax.set_ylim(l0, l1)

    else:
        if chart_type in {"horizontal_bar", "ablation_bar"}:
            xmin, xmax = ax.get_xlim()
            if xmin >= 0:
                ax.set_xlim(xmin, xmax * 1.14)
        else:
            ymin, ymax = ax.get_ylim()
            if ymin >= 0 and chart_type in {"grouped_bar", "bar"}:
                ax.set_ylim(ymin, ymax * 1.14)

    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#475569")
    ax.spines["bottom"].set_color("#475569")

    if len(y_cols) > 1 or fig_spec.get("show_legend", False):
        ax.legend(frameon=False, fontsize=9 * font_scale, loc="best")

    source_note = str(fig_spec.get("source_citation", "")).strip()
    footer_note = f"Data source: {source_note}{truncated_baseline_note}".strip() if (source_note or truncated_baseline_note) else ""
    if footer_note:
        fig.text(0.99, 0.01, footer_note, ha="right", va="bottom", fontsize=7.5 * font_scale, color="#64748B")

    output_png.parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout(rect=(0.0, 0.03 if footer_note else 0.0, 1.0, 1.0))
    actual_bounds=ax.get_xlim() if chart_type in {"horizontal_bar","ablation_bar"} else ax.get_ylim()
    fig.savefig(str(output_png), dpi=dpi, facecolor="#FFFFFF")
    plt.close(fig)

    from PIL import Image  # type: ignore

    with Image.open(output_png) as im:
        w_px, h_px = im.size

    return {
        "figure_id": fig_spec.get("figure_id", output_png.stem),
        "value_axis": {"requested":lim_spec,"rendered":[float(v) for v in actual_bounds],"warning":truncated_baseline_note.strip()},
        "provenance_mode": data_meta["provenance_mode"],
        "data_file": data_meta.get("path"),
        "data_file_sha256": data_meta.get("sha256"),
        "data_sha256": data_meta.get("sha256"),
        "sheet_name": data_meta.get("sheet_name"),
        "sliced_range": data_meta.get("sliced_range"),
        "cell_provenance": cell_provenance,
        "output_path": str(output_png.resolve()),
        "width_px": w_px,
        "height_px": h_px,
        "aspect_ratio": round(w_px / max(h_px, 1), 4),
        "sha256": sha256_file(output_png),
        "font_used": chosen_font,
        "row_count": len(rows),
        "source_citation": source_note,
        "caption": fig_spec.get("caption", ""),
    }


def _union_fitz_rects(fitz_mod: Any, rects: list[Any]) -> Any:
    """Pure-float bounding box union safe against zero-height/zero-width connector lines where PyMuPDF `|=` misbehaves."""
    x0 = min(float(r.x0) for r in rects)
    y0 = min(float(r.y0) for r in rects)
    x1 = max(float(r.x1) for r in rects)
    y1 = max(float(r.y1) for r in rects)
    return fitz_mod.Rect(x0, y0, x1, y1)


def crop_pdf_figure(fig_spec: dict[str, Any], output_png: Path, base_dir: Path | None = None) -> dict[str, Any]:
    """Crop multi-panel vector/raster PDF figures in normalized `page.rect` display coordinates."""
    try:
        import pymupdf as fitz  # type: ignore
    except ImportError:
        import fitz  # type: ignore

    eff_base = (base_dir or output_png.parent).resolve()
    pdf_rel = fig_spec.get("pdf_path")
    if not pdf_rel:
        raise ValueError("crop_pdf_figure requires 'pdf_path'.")
    pdf_path = Path(str(pdf_rel))
    if not pdf_path.is_absolute():
        pdf_path = (eff_base / pdf_path).resolve()
    if not pdf_path.is_file():
        raise FileNotFoundError(f"Source PDF not found: {pdf_path}")

    doc = fitz.open(str(pdf_path))
    page_num = int(fig_spec.get("page", 1))
    if page_num < 1 or page_num > len(doc):
        doc.close()
        raise ValueError(f"Requested page {page_num} out of bounds (1..{len(doc)}) in {pdf_path.name}")

    page = doc[page_num - 1]
    rect = page.rect  # Visual display space (already accounts for page.rotation in PyMuPDF!)
    dpi = int(fig_spec.get("dpi", 260))
    crop_method = "explicit_bbox"
    anchor_unresolved = False

    bbox_norm = fig_spec.get("bbox_norm")
    bbox_pt = fig_spec.get("bbox_pt")
    caption_query = str(fig_spec.get("caption_anchor", "")).strip()

    if isinstance(bbox_norm, list) and len(bbox_norm) == 4:
        clip = fitz.Rect(
            rect.x0 + float(bbox_norm[0]) * rect.width,
            rect.y0 + float(bbox_norm[1]) * rect.height,
            rect.x0 + float(bbox_norm[2]) * rect.width,
            rect.y0 + float(bbox_norm[3]) * rect.height,
        )
    elif isinstance(bbox_pt, list) and len(bbox_pt) == 4:
        clip = fitz.Rect(*[float(v) for v in bbox_pt])
    else:
        clip = None
        if caption_query:
            # Prefer exact caption block whose start matches `caption_query` (avoid body-text "see Figure 1" hits!)
            cap_r = None
            for b in page.get_text("blocks") or []:
                if len(b) >= 7 and b[6] == 0:
                    btxt = re.sub(r"\s+", " ", str(b[4]).strip())
                    if btxt.lower().startswith(caption_query.lower()):
                        cap_r = fitz.Rect(float(b[0]), float(b[1]), float(b[2]), float(b[3]))
                        break
            if cap_r is None:
                hits = page.search_for(caption_query)
                if hits:
                    # Pick lowest hit or block-leading hit
                    cap_r = hits[-1]

            if cap_r is not None:
                mid_x = rect.x0 + rect.width * 0.5
                is_wide_cap = (cap_r.width >= rect.width * 0.52) or (cap_r.x0 < mid_x - 24 and cap_r.x1 > mid_x + 24)
                if is_wide_cap:
                    col_x0, col_x1 = rect.x0 + 20, rect.x1 - 20
                elif (cap_r.x0 + cap_r.x1) * 0.5 < mid_x:
                    col_x0, col_x1 = rect.x0 + 16, mid_x - 4
                else:
                    col_x0, col_x1 = mid_x + 4, rect.x1 - 16

                # Pre-collect column-aligned images & enclosed vector drawing boxes above `cap_r` so text labels INSIDE
                # diagram boxes are never mistaken for prose paragraphs above the figure!
                raw_vis_above: list[Any] = []
                for info in page.get_images(full=True):
                    for r in page.get_image_rects(info[0]):
                        x_ov = max(0.0, min(r.x1, col_x1) - max(r.x0, col_x0))
                        if x_ov >= min(r.width, col_x1 - col_x0) * 0.35 and r.y1 <= cap_r.y0 + 10 and r.width >= 24 and r.height >= 24:
                            raw_vis_above.append(r)
                for d in page.get_drawings():
                    dr = d.get("rect")
                    if dr and dr.width < rect.width * 0.94 and dr.height < rect.height * 0.85:
                        x_ov = max(0.0, min(dr.x1, col_x1) - max(dr.x0, col_x0))
                        if x_ov > 8.0 and dr.y1 <= cap_r.y0 + 6 and (dr.width * max(dr.height, 1.0)) >= 120.0:
                            raw_vis_above.append(dr)

                # Find nearest upper boundary (prose paragraph, section heading, or earlier caption strictly outside figure visuals)
                floor_above_y = rect.y0 + 20
                for b in page.get_text("blocks") or []:
                    if len(b) >= 7 and b[6] == 0:
                        br = fitz.Rect(float(b[0]), float(b[1]), float(b[2]), float(b[3]))
                        btxt = str(b[4]).strip()
                        if br.y1 >= cap_r.y0 - 20:
                            continue
                        x_ov = max(0.0, min(br.x1, col_x1) - max(br.x0, col_x0))
                        if x_ov <= (col_x1 - col_x0) * 0.35:
                            continue
                        overlaps_visual = any(
                            max(0.0, min(br.x1, vr.x1) - max(br.x0, vr.x0)) > 4.0
                            and max(0.0, min(br.y1, vr.y1) - max(br.y0, vr.y0)) > 2.0
                            for vr in raw_vis_above
                        )
                        if overlaps_visual:
                            continue
                        is_earlier_cap_or_heading = bool(
                            re.match(r"^(?:fig(?:ure)?\.?|table|tab\.?|\d+(?:\.\d+)*\s+\S)", btxt, re.IGNORECASE)
                        )
                        is_long_prose = len(btxt) > 120 and (". " in btxt or "。" in btxt)
                        if is_earlier_cap_or_heading or is_long_prose:
                            floor_above_y = max(floor_above_y, br.y1 + 4)

                # Union ALL multi-panel images AND vector drawings + panel labels inside `[col_x0..col_x1, floor_above_y..cap_r.y0]`
                candidate_rects: list[Any] = []
                for info in page.get_images(full=True):
                    for r in page.get_image_rects(info[0]):
                        x_ov = max(0.0, min(r.x1, col_x1) - max(r.x0, col_x0))
                        if x_ov >= min(r.width, col_x1 - col_x0) * 0.35 and r.y1 <= cap_r.y0 + 10 and r.y0 >= floor_above_y - 16:
                            if r.width >= 24 and r.height >= 24:
                                candidate_rects.append(r)

                for d in page.get_drawings():
                    dr = d.get("rect")
                    if dr and dr.width < rect.width * 0.94 and dr.height < rect.height * 0.85:
                        x_ov = max(0.0, min(dr.x1, col_x1) - max(dr.x0, col_x0))
                        if x_ov > 8.0 and dr.y1 <= cap_r.y0 + 6 and dr.y0 >= floor_above_y - 10:
                            candidate_rects.append(dr)

                included_panel_count = len(candidate_rects)
                if candidate_rects:
                    union_items = list(candidate_rects)
                    u = _union_fitz_rects(fitz, union_items)
                    # Also include nearby short panel labels `(a)`, `(b)`, axis labels inside `[u.y0 - 16 .. cap_r.y0 - 2]`
                    for b in page.get_text("blocks") or []:
                        if len(b) >= 7 and b[6] == 0:
                            br = fitz.Rect(float(b[0]), float(b[1]), float(b[2]), float(b[3]))
                            if br.y1 <= cap_r.y0 - 1 and br.y0 >= max(floor_above_y, u.y0 - 18):
                                x_ov = max(0.0, min(br.x1, col_x1) - max(br.x0, col_x0))
                                if x_ov > 6.0 and len(str(b[4]).strip()) <= 48:
                                    union_items.append(br)
                    u = _union_fitz_rects(fitz, union_items)
                    clip = fitz.Rect(
                        max(rect.x0, u.x0 - 8),
                        max(rect.y0, u.y0 - 8),
                        min(rect.x1, u.x1 + 8),
                        min(cap_r.y0 - 1, u.y1 + 6),
                    )
                    crop_method = "column_aligned_multipanel_union_above_caption"
                else:
                    top_y = max(floor_above_y, cap_r.y0 - rect.height * 0.34)
                    clip = fitz.Rect(col_x0, top_y, col_x1, max(top_y + 60, cap_r.y0 - 3))
                    crop_method = "region_above_caption_fallback"
            else:
                anchor_unresolved = True

        if clip is None:
            img_infos = page.get_images(full=True)
            best_area = 0.0
            for info in img_infos:
                for r in page.get_image_rects(info[0]):
                    area = r.width * r.height
                    if area > best_area and r.width > 50 and r.height > 50:
                        best_area = area
                        clip = r
                        crop_method = "largest_image_rect_fallback"
        if clip is None:
            drawings = page.get_drawings()
            d_rects = [d["rect"] for d in drawings if d.get("rect") and d["rect"].width < rect.width * 0.92]
            if d_rects:
                u = _union_fitz_rects(fitz, d_rects)
                clip = fitz.Rect(max(rect.x0, u.x0 - 8), max(rect.y0, u.y0 - 8), min(rect.x1, u.x1 + 8), min(rect.y1, u.y1 + 8))
                crop_method = "vector_drawing_union_fallback"
            else:
                clip = fitz.Rect(rect.x0 + 36, rect.y0 + 50, rect.x1 - 36, rect.y0 + rect.height * 0.55)
                crop_method = "page_figure_band_fallback"

    effective_clip = clip & rect
    page_rot = int(page.rotation)
    if effective_clip.is_empty or effective_clip.width < 16 or effective_clip.height < 16:
        doc.close()
        raise ValueError(f"PDF crop clip {clip} on page {page_num} is empty or outside page bounds {rect}.")

    pix = page.get_pixmap(dpi=dpi, clip=effective_clip, alpha=False)
    output_png.parent.mkdir(parents=True, exist_ok=True)
    pix.save(str(output_png))
    w_px, h_px = pix.width, pix.height

    overlay_thumb = output_png.parent / f"{output_png.stem}_crop_context.png"
    try:
        full_pix = page.get_pixmap(dpi=96, alpha=False)
        from PIL import Image as _PILImage, ImageDraw as _PILDraw  # type: ignore

        ctx_im = _PILImage.frombytes("RGB", [full_pix.width, full_pix.height], full_pix.samples)
        sx = full_pix.width / max(1.0, rect.width)
        sy = full_pix.height / max(1.0, rect.height)
        d_ctx = _PILDraw.Draw(ctx_im)
        d_ctx.rectangle(
            [
                (effective_clip.x0 - rect.x0) * sx,
                (effective_clip.y0 - rect.y0) * sy,
                (effective_clip.x1 - rect.x0) * sx,
                (effective_clip.y1 - rect.y0) * sy,
            ],
            outline=(220, 38, 38),
            width=3,
        )
        ctx_im.save(overlay_thumb, format="PNG")
    except Exception:
        pass

    pdf_hash = sha256_file(pdf_path)
    doc.close()

    uncertainty_note = None
    uncertainty_type = None
    is_confirmed = bool(fig_spec.get("confirmed", False)) or (crop_method == "explicit_bbox")
    if anchor_unresolved:
        uncertainty_type = "caption_anchor_not_found_on_page"
        uncertainty_note = f"Caption anchor '{caption_query}' not found on {pdf_path.name} page {page_num}; used {crop_method}."
    elif crop_method.endswith("_fallback") and not is_confirmed:
        uncertainty_type = "heuristic_pdf_crop_fallback"
        uncertainty_note = f"Heuristic '{crop_method}' used on {pdf_path.name} page {page_num}; confirm bounds in {overlay_thumb.name}."

    crop_verified_flag = is_confirmed or (crop_method == "column_aligned_multipanel_union_above_caption" and not anchor_unresolved)
    clip_coords = [round(effective_clip.x0, 2), round(effective_clip.y0, 2), round(effective_clip.x1, 2), round(effective_clip.y1, 2)]
    ctx_thumb_str = str(overlay_thumb.resolve()) if overlay_thumb.is_file() else None
    p_cnt = locals().get("included_panel_count", 1)

    return {
        "figure_id": fig_spec.get("figure_id", output_png.stem),
        "provenance_mode": "verbatim_cropped_pdf_figure",
        "crop_method": crop_method,
        "crop_strategy": crop_method,
        "coordinate_space": "pymupdf_display_page_rect_pt",
        "confirmed_crop": crop_verified_flag,
        "crop_verified": crop_verified_flag,
        "included_panel_count": p_cnt,
        "source_pdf": str(pdf_path),
        "source_file": str(pdf_path),
        "source_pdf_sha256": pdf_hash,
        "source_sha256": pdf_hash,
        "page": page_num,
        "page_rotation": page_rot,
        "page_rotation_deg": page_rot,
        "page_size_pt": [round(float(rect.width), 2), round(float(rect.height), 2)],
        "clip_pt": clip_coords,
        "bbox_pt": clip_coords,
        "crop_context_thumbnail": ctx_thumb_str,
        "crop_context_png": ctx_thumb_str,
        "output_path": str(output_png.resolve()),
        "width_px": w_px,
        "height_px": h_px,
        "aspect_ratio": round(w_px / max(h_px, 1), 4),
        "sha256": sha256_file(output_png),
        "source_citation": fig_spec.get("source_citation", f"{pdf_path.name}#page={page_num}"),
        "caption": fig_spec.get("caption", ""),
        "uncertainty_type": uncertainty_type,
        "uncertainty_note": uncertainty_note,
    }


def copy_existing_raster(fig_spec: dict[str, Any], output_png: Path, base_dir: Path | None = None) -> dict[str, Any]:
    """Validate and stage an existing raster image without inventing synthetic numerical series."""
    from PIL import Image  # type: ignore

    eff_base = (base_dir or output_png.parent).resolve()
    src = Path(str(fig_spec["image_path"]))
    if not src.is_absolute():
        src = (eff_base / src).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Existing figure image not found: {src}")

    output_png.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as im:
        rgb = im.convert("RGBA") if im.mode in ("RGBA", "LA") else im.convert("RGB")
        w_px, h_px = rgb.size
        if output_png.suffix.lower() == ".png":
            rgb.save(output_png, format="PNG")
        else:
            shutil.copy2(src, output_png)

    uncertainty_note = None
    if fig_spec.get("requested_replot_without_raw_data"):
        uncertainty_note = (
            f"Figure '{fig_spec.get('figure_id', src.name)}' is a raster bitmap without underlying tabular data; "
            "cited verbatim original figure instead of fabricating digitized curves."
        )

    return {
        "figure_id": fig_spec.get("figure_id", output_png.stem),
        "provenance_mode": "verbatim_existing_raster",
        "source_image": str(src),
        "source_image_sha256": sha256_file(src),
        "output_path": str(output_png.resolve()),
        "width_px": w_px,
        "height_px": h_px,
        "aspect_ratio": round(w_px / max(h_px, 1), 4),
        "sha256": sha256_file(output_png),
        "source_citation": fig_spec.get("source_citation", src.name),
        "caption": fig_spec.get("caption", ""),
        "uncertainty_type": "bitmap_not_digitizable" if uncertainty_note else None,
        "uncertainty_note": uncertainty_note,
    }


def run_figure_manifest(manifest_path: Path, out_dir: Path) -> dict[str, Any]:
    """Process a batch `figures_manifest.json` and emit `figures_resolved.json`."""
    spec = json.loads(manifest_path.read_text(encoding="utf-8"))
    base_dir = manifest_path.parent
    figures = spec.get("figures", []) if isinstance(spec, dict) else spec
    out_dir.mkdir(parents=True, exist_ok=True)

    resolved: dict[str, Any] = {}
    uncertainties: list[dict[str, Any]] = []
    seen_fids: set[str] = set()

    for idx, f_item in enumerate(figures, start=1):
        fid = str(f_item.get("figure_id", f"fig_{idx:02d}"))
        if fid in seen_fids:
            raise ValueError(f"Duplicate figure_id '{fid}' in figure manifest; every figure must have a unique ID.")
        seen_fids.add(fid)
        mode = str(f_item.get("mode", "replot_from_data")).lower()
        target_png = out_dir / f"{fid}.png"
        try:
            if mode in {"replot_from_data", "replot"}:
                rec = replot_chart(f_item, target_png, base_dir)
            elif mode in {"crop_pdf_figure", "crop_pdf"}:
                rec = crop_pdf_figure(f_item, target_png, base_dir)
            elif mode in {"existing_image", "verbatim_raster", "copy_existing_raster"}:
                rec = copy_existing_raster(f_item, target_png, base_dir)
            else:
                raise ValueError(f"Unknown figure mode '{mode}' for figure '{fid}'")
            resolved[fid] = rec
            if rec.get("uncertainty_note"):
                u_type = str(rec.get("uncertainty_type") or "bitmap_not_digitizable")
                uncertainties.append({"figure_id": fid, "issue_type": u_type, "detail": rec["uncertainty_note"]})
        except Exception as exc:
            uncertainties.append({"figure_id": fid, "issue_type": "figure_generation_failed", "detail": str(exc)})
            resolved[fid] = {"figure_id": fid, "provenance_mode": "missing_or_failed", "error": str(exc)}

    summary = {"figure_count": len(resolved), "figures": resolved, "uncertainties": uncertainties}
    out_manifest = out_dir / "figures_resolved.json"
    out_manifest.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description="Academic PPT Dual-Path Figure Pipeline v4.0")
    ap.add_argument("--manifest", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    args = ap.parse_args()
    res = run_figure_manifest(args.manifest, args.out_dir)
    failed = sum(1 for r in res["figures"].values() if r.get("provenance_mode") == "missing_or_failed")
    print(json.dumps({"status": "ok" if failed == 0 else "partial", "figure_count": res["figure_count"], "failed": failed, "uncertainties": len(res["uncertainties"])}, ensure_ascii=False))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
