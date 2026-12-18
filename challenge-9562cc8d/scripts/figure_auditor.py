#!/usr/bin/env python3
"""Independent 7-Gate Post-Render Scientific Figure, SVG Mark-Level & Layout Auditor (v5.0).

v5.0 upgrades from Round-2 (v3) forensic audit:
1. Direct Exported SVG Mark-to-Source Verification (`_verify_svg_plotted_marks_against_source`):
   parses `<g id="panel_{i}_frame">`, `<g id="panel_{i}_ci_...">`, `<g id="panel_{i}_est_...">`,
   and `<g id="panel_{i}_hmcell_{r}_{c}">` directly from the exported `.svg` XML on disk, transforms
   plotted SVG paths back into data coordinates, and checks BOTH plotted CI endpoints, point estimates,
   heatmap cell annotations, non-interpolating cross-sectional cohorts, and complete source feature
   coverage — catching export defects even when `plot_manifest.json` is untouched!
2. Direct SVG & Renderer Interior Layout Overlap Gate (`typography_and_layout_integrity`):
   verifies `>= 7.0 pt` minimum rendered font size AND parses exported `.svg` legend frames, transforms,
   and text anchors to catch shifted legends overlapping ticks/labels or clipped outside the viewBox.
3. Actual Artist Accessibility & Legend-Symbol Equivalence (`colorblind_and_grayscale_contrast`):
   extracts `<defs>` marker paths and fill colors from `<g id="legend_*">` and `<g id="panel_*_est_*">`
   in the exported `.svg` to catch swapped cultivar symbols, missing categorical scatter redundancy, or
   low-contrast heatmap cell text against actual `PuOr` cell colors.
4. Strict PDF Font Stream & SVG Width Gate (`vector_and_font_embedding`): requires actual `/FontFile*`
   embedded font program streams (never `/CIDFontType2` alone) and fails if prescribed SVG/PDF physical
   widths are missing or unparseable.
5. Per-Panel Separate Caption Gate (`self_contained_caption`): validates each `### Panel (...)` section
   independently for its own population `N`, units, marks/intervals, foregrounded test family, and actual
   manifest filename.
"""
from __future__ import annotations

import argparse
import ast
import itertools
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import matplotlib
import numpy as np
import pandas as pd
from PIL import Image
from scipy import stats

from chart_recommender import _bonett_wright_ci, _fisher_z_ci, _holm_adjust_optional
from contract_guard import atomic_write_json, sanitize_for_strict_json, sha256_file
from data_profiler import compute_series_stats, load_scientific_dataset, profile_and_clean_dataframe

PROTANOPIA_MAT = np.array([
    [0.152286, 1.052583, -0.204868],
    [0.114503, 0.786281, 0.099216],
    [-0.003882, -0.048116, 1.051998],
], dtype=float)

DEUTERANOPIA_MAT = np.array([
    [0.367322, 0.860646, -0.227968],
    [0.280085, 0.672501, 0.047413],
    [-0.011820, 0.042940, 0.968881],
], dtype=float)

FORBIDDEN_SKILL_IMPORTS = {
    "contract_guard", "data_profiler", "chart_recommender", "pub_plotter", "figure_auditor", "viz_toolkit", "self_benchmark"
}
APPROVED_CONTINUOUS_CMAPS = {"cividis", "viridis", "plasma", "magma", "inferno", "puor", "rdbu", "rdbu_r", "coolwarm"}
BANNED_CMAPS = {"jet", "hsv", "rainbow", "gist_rainbow", "nipy_spectral", "prism"}


def _gid_slug(s: Any) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", str(s)).strip("_")
    return cleaned[:40] if cleaned else "item"


def hex_to_linear_rgb(hex_color: str) -> np.ndarray:
    h = hex_color.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    if len(h) != 6 or not re.fullmatch(r"[0-9a-fA-F]{6}", h):
        return np.array([0.0, 0.0, 0.0], dtype=float)
    srgb = np.array([int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4)], dtype=float)
    return np.where(srgb <= 0.04045, srgb / 12.92, ((srgb + 0.055) / 1.055) ** 2.4)


def linear_rgb_to_lab(lin_rgb: np.ndarray) -> np.ndarray:
    m_xyz = np.array([
        [0.4124564, 0.3575761, 0.1804375],
        [0.2126729, 0.7151522, 0.0721750],
        [0.0193339, 0.1191920, 0.9503041],
    ], dtype=float)
    xyz = m_xyz @ np.clip(lin_rgb, 0.0, 1.0)
    ref_d65 = np.array([0.95047, 1.00000, 1.08883], dtype=float)
    t = xyz / ref_d65
    delta = 6.0 / 29.0
    f = np.where(t > delta**3, np.cbrt(t), t / (3.0 * delta**2) + 4.0 / 29.0)
    L = 116.0 * f[1] - 16.0
    a = 500.0 * (f[0] - f[1])
    b = 200.0 * (f[1] - f[2])
    return np.array([L, a, b], dtype=float)


def _wcag_contrast_hex(fg_hex: str, bg_rgba: tuple[float, float, float, float]) -> float:
    alpha = float(bg_rgba[3]) if len(bg_rgba) >= 4 else 1.0
    comp = np.array([
        float(bg_rgba[0]) * alpha + (1.0 - alpha),
        float(bg_rgba[1]) * alpha + (1.0 - alpha),
        float(bg_rgba[2]) * alpha + (1.0 - alpha),
    ], dtype=float)
    lin_bg = np.where(comp <= 0.04045, comp / 12.92, ((comp + 0.055) / 1.055) ** 2.4)
    y_bg = float(0.2126 * lin_bg[0] + 0.7152 * lin_bg[1] + 0.0722 * lin_bg[2])
    lin_fg = hex_to_linear_rgb(fg_hex)
    y_fg = float(0.2126 * lin_fg[0] + 0.7152 * lin_fg[1] + 0.0722 * lin_fg[2])
    return float((max(y_fg, y_bg) + 0.05) / (min(y_fg, y_bg) + 0.05))


def _parse_svg_length_to_mm(val_str: str | None) -> float | None:
    if not val_str:
        return None
    s = str(val_str).strip()
    m = re.match(r"^([0-9]+(?:\.[0-9]+)?)\s*(pt|px|mm|cm|in)?$", s)
    if not m:
        return None
    num = float(m.group(1))
    if num <= 0:
        return None
    unit = (m.group(2) or "px").lower()
    if unit == "mm":
        return num
    if unit == "cm":
        return num * 10.0
    if unit == "in":
        return num * 25.4
    if unit == "pt":
        return (num / 72.0) * 25.4
    if unit == "px":
        return (num / 96.0) * 25.4
    return None


def _parse_svg_length_to_pt(val_str: str | None) -> float | None:
    mm = _parse_svg_length_to_mm(val_str)
    return (mm / 25.4) * 72.0 if mm is not None else None


def _parse_translate(transform_str: str | None) -> tuple[float, float]:
    if not transform_str:
        return (0.0, 0.0)
    tx, ty = 0.0, 0.0
    for m in re.finditer(r"translate\(\s*([+-]?\d+(?:\.\d+)?)(?:[\s,]+([+-]?\d+(?:\.\d+)?))?\s*\)", transform_str):
        tx += float(m.group(1))
        if m.group(2) is not None:
            ty += float(m.group(2))
    return (tx, ty)


def _parse_path_xy_coords(d_attr: str | None) -> list[tuple[float, float]]:
    if not d_attr:
        return []
    nums = [float(x) for x in re.findall(r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", d_attr)]
    return [(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]


def _extract_style_prop(elem: ET.Element, prop: str) -> str | None:
    if prop in elem.attrib:
        return elem.attrib[prop].strip()
    st = elem.attrib.get("style", "")
    m = re.search(rf"(?:^|;)\s*{re.escape(prop)}\s*:\s*([^;]+)", st)
    return m.group(1).strip() if m else None


def _normalize_svg_color(col_str: str | None) -> str | None:
    if not col_str:
        return None
    s = col_str.strip().lower()
    if s in ("none", "transparent"):
        return None
    if s == "white":
        return "#FFFFFF"
    if s == "black":
        return "#000000"
    if re.fullmatch(r"#[0-9a-f]{6}", s):
        return s.upper()
    if re.fullmatch(r"#[0-9a-f]{3}", s):
        return "#" + "".join(ch * 2 for ch in s[1:]).upper()
    m_rgb = re.match(r"rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", s)
    if m_rgb:
        return "#{:02X}{:02X}{:02X}".format(int(m_rgb.group(1)), int(m_rgb.group(2)), int(m_rgb.group(3)))
    return s.upper()


def _parse_svg_scene_index(svg_path: Path) -> dict[str, Any]:
    """Parse exported `.svg` XML into an index of `<defs>`, `gid` groups, cumulative transforms, frames, and text boxes."""
    if not svg_path.is_file():
        return {"valid": False, "error": f"SVG missing: {svg_path}"}
    raw_txt = svg_path.read_text(encoding="utf-8", errors="replace")
    try:
        root = ET.fromstring(raw_txt)
    except ET.ParseError as exc:
        return {"valid": False, "error": f"SVG XML parse error: {exc}"}

    defs_paths: dict[str, str] = {}
    for elem in root.iter():
        eid = elem.attrib.get("id")
        if eid and elem.tag.endswith("path") and "d" in elem.attrib:
            defs_paths[eid] = elem.attrib["d"].strip()

    view_w_pt = _parse_svg_length_to_pt(root.attrib.get("width"))
    view_h_pt = _parse_svg_length_to_pt(root.attrib.get("height"))
    if (view_w_pt is None or view_h_pt is None) and "viewBox" in root.attrib:
        vb = [float(x) for x in re.findall(r"[+-]?\d+(?:\.\d+)?", root.attrib["viewBox"])]
        if len(vb) == 4:
            view_w_pt = view_w_pt or vb[2]
            view_h_pt = view_h_pt or vb[3]

    groups_by_id: dict[str, dict[str, Any]] = {}
    legend_boxes: list[dict[str, Any]] = []
    text_boxes: list[dict[str, Any]] = []
    min_svg_font_pt = float("inf")

    def _walk(node: ET.Element, acc_tx: float, acc_ty: float, active_legend: str | None, active_gid: str | None) -> None:
        nonlocal min_svg_font_pt
        l_tx, l_ty = _parse_translate(node.attrib.get("transform"))
        cur_tx, cur_ty = acc_tx + l_tx, acc_ty + l_ty
        nid = node.attrib.get("id")
        cur_leg = active_legend
        cur_gid = active_gid
        if nid:
            if nid.startswith("legend_") and "_handle_" not in nid and "_text_" not in nid and not nid.endswith("_frame"):
                cur_leg = nid
            groups_by_id[nid] = {"elem": node, "tx": cur_tx, "ty": cur_ty, "in_legend": cur_leg}
            cur_gid = nid

        if nid and nid.endswith("_frame") and nid.startswith("legend_"):
            for ch in node.iter():
                if ch.tag.endswith("path") and "d" in ch.attrib:
                    pts = [(x + cur_tx, y + cur_ty) for x, y in _parse_path_xy_coords(ch.attrib.get("d"))]
                    if len(pts) >= 3:
                        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
                        legend_boxes.append({
                            "id": nid,
                            "bbox_pt": [min(xs), min(ys), max(xs), max(ys)],
                        })
                        break

        if node.tag.endswith("text"):
            txt_content = "".join(node.itertext()).strip()
            if txt_content:
                fs_str = _extract_style_prop(node, "font-size")
                fs_pt = 8.0
                if fs_str:
                    m_fs = re.match(r"([0-9]+(?:\.[0-9]+)?)", fs_str)
                    if m_fs:
                        fs_pt = float(m_fs.group(1))
                        min_svg_font_pt = min(min_svg_font_pt, fs_pt)
                else:
                    font_sh = _extract_style_prop(node, "font") or ""
                    m_sh = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(?:px|pt)", font_sh)
                    if m_sh:
                        fs_pt = float(m_sh.group(1))
                        min_svg_font_pt = min(min_svg_font_pt, fs_pt)
                x_attr = float(node.attrib.get("x", "0") or 0.0) + cur_tx
                y_attr = float(node.attrib.get("y", "0") or 0.0) + cur_ty
                rot_m = re.search(r"rotate\(\s*([+-]?\d+(?:\.\d+)?)", node.attrib.get("transform", ""))
                rot_deg = abs(float(rot_m.group(1))) if rot_m else 0.0
                est_w = max(fs_pt * 0.8, len(txt_content) * fs_pt * 0.50)
                est_h = fs_pt * 0.95
                anchor = (_extract_style_prop(node, "text-anchor") or "start").lower()
                if rot_deg >= 20.0:
                    rad = math.radians(rot_deg)
                    bw = est_w * math.cos(rad) + est_h * math.sin(rad)
                    bh = est_w * math.sin(rad) + est_h * math.cos(rad)
                    bx0 = x_attr - bw if anchor == "end" else (x_attr - 0.5 * bw if anchor == "middle" else x_attr)
                    by0 = y_attr - 0.3 * bh
                    bbox_pt = [bx0, by0, bx0 + bw, by0 + bh]
                else:
                    bx0 = x_attr - est_w if anchor == "end" else (x_attr - 0.5 * est_w if anchor == "middle" else x_attr)
                    by0 = y_attr - 0.82 * est_h
                    bbox_pt = [bx0, by0, bx0 + est_w, by0 + est_h]
                text_boxes.append({
                    "gid": cur_gid or "",
                    "in_legend": cur_leg,
                    "text": txt_content,
                    "fill": _normalize_svg_color(_extract_style_prop(node, "fill")),
                    "font_size_pt": fs_pt,
                    "bbox_pt": bbox_pt,
                })

        for child in list(node):
            _walk(child, cur_tx, cur_ty, cur_leg, cur_gid)

    _walk(root, 0.0, 0.0, None, None)
    return {
        "valid": True,
        "view_w_pt": view_w_pt,
        "view_h_pt": view_h_pt,
        "defs_paths": defs_paths,
        "groups_by_id": groups_by_id,
        "legend_boxes": legend_boxes,
        "text_boxes": text_boxes,
        "min_svg_font_pt": min_svg_font_pt if math.isfinite(min_svg_font_pt) else None,
    }


def _classify_svg_marker_shape(path_d: str | None) -> str:
    """Compute a scale-invariant geometric shape signature for an SVG `<defs><path>` marker."""
    if not path_d:
        return "none"
    if re.search(r"[CcQqSsTtAa]", path_d):
        return "circle"
    pts = _parse_path_xy_coords(path_d)
    if not pts:
        return "empty"
    uniq: list[tuple[float, float]] = []
    for px, py in pts:
        if not any(math.hypot(px - ux, py - uy) < 1e-3 for ux, uy in uniq):
            uniq.append((px, py))
    k = len(uniq)
    if k < 3:
        return f"deg_{k}"
    xs = [p[0] for p in uniq]
    ys = [p[1] for p in uniq]
    cx = 0.5 * (min(xs) + max(xs))
    cy = 0.5 * (min(ys) + max(ys))
    rx = max(1e-6, 0.5 * (max(xs) - min(xs)))
    ry = max(1e-6, 0.5 * (max(ys) - min(ys)))
    norm_v = [((x - cx) / rx, (y - cy) / ry) for x, y in uniq]
    if k == 3:
        # In SVG screen coords (+y is downward), an upward-pointing triangle has 1 apex near y = -1 and 2 base corners near y = +1
        top_cnt = sum(1 for _, ny in norm_v if ny < 0.0)
        return "triangle_up" if top_cnt == 1 else "triangle_down"
    if k == 4:
        if all(abs(abs(nx) - 1.0) < 0.28 and abs(abs(ny) - 1.0) < 0.28 for nx, ny in norm_v):
            return "square"
        if all((abs(nx) < 0.28 or abs(ny) < 0.28) for nx, ny in norm_v):
            return "diamond"
        return "quad"
    if k == 5:
        return "pentagon"
    return f"poly_{k}"


def _extract_group_marker_and_color(
    grp_entry: dict[str, Any],
    defs_paths: dict[str, str],
) -> tuple[str | None, str | None, list[tuple[float, float]]]:
    """Extract `(marker_path_d, fill_or_stroke_hex, coordinates_pt)` from a tagged SVG `<g>` node."""
    node: ET.Element = grp_entry["elem"]
    tx, ty = float(grp_entry["tx"]), float(grp_entry["ty"])
    marker_d: str | None = None
    color_hex: str | None = None
    coords: list[tuple[float, float]] = []

    for el in node.iter():
        l_tx, l_ty = _parse_translate(el.attrib.get("transform")) if el is not node else (0.0, 0.0)
        if el.tag.endswith("use"):
            href = el.attrib.get("{http://www.w3.org/1999/xlink}href") or el.attrib.get("href") or ""
            ref_id = href.lstrip("#")
            if ref_id in defs_paths:
                marker_d = defs_paths[ref_id]
            fill_c = _normalize_svg_color(_extract_style_prop(el, "fill"))
            stroke_c = _normalize_svg_color(_extract_style_prop(el, "stroke"))
            # Open singleton markers have white fill and colored stroke; filled group markers have colored fill
            color_hex = fill_c if (fill_c and fill_c != "#FFFFFF") else (stroke_c or fill_c)
            ux = float(el.attrib.get("x", "0") or 0.0) + tx + l_tx
            uy = float(el.attrib.get("y", "0") or 0.0) + ty + l_ty
            coords.append((ux, uy))
        elif el.tag.endswith("path") and "d" in el.attrib:
            pts = [(x + tx + l_tx, y + ty + l_ty) for x, y in _parse_path_xy_coords(el.attrib.get("d"))]
            coords.extend(pts)
            if color_hex is None:
                stroke_c = _normalize_svg_color(_extract_style_prop(el, "stroke"))
                fill_c = _normalize_svg_color(_extract_style_prop(el, "fill"))
                color_hex = stroke_c or fill_c
    return marker_d, color_hex, coords


def audit_typography_and_layout(manifest: dict[str, Any], svg_scene: dict[str, Any]) -> dict[str, Any]:
    """Gate 3: Verify `>= 7.0 pt` font floor, renderer bbox check, AND exported SVG legend-vs-tick non-overlap."""
    issues: list[str] = []
    actual_min_pt = float(manifest.get("actual_min_rendered_fontsize_pt", 0.0))
    if actual_min_pt < 7.0:
        issues.append(f"Minimum rendered font size {actual_min_pt} pt < 7.0 pt floor")

    ren_layout = manifest.get("renderer_layout_audit") or {}
    if ren_layout and not ren_layout.get("passed", True):
        issues.extend([f"renderer_bbox:{v}" for v in (ren_layout.get("violations") or [])])

    if not svg_scene.get("valid"):
        issues.append(f"Cannot audit SVG layout: {svg_scene.get('error')}")
        return {"passed": False, "actual_min_rendered_fontsize_pt": actual_min_pt, "issues": issues}

    svg_min_pt = svg_scene.get("min_svg_font_pt")
    if svg_min_pt is not None and float(svg_min_pt) < 6.90:
        issues.append(f"Exported SVG contains <text> element with font-size={svg_min_pt:.2f}pt < 7.0pt")

    vw, vh = svg_scene.get("view_w_pt"), svg_scene.get("view_h_pt")
    leg_boxes = svg_scene.get("legend_boxes") or []
    txt_boxes = svg_scene.get("text_boxes") or []

    for lb in leg_boxes:
        b = lb["bbox_pt"]
        if vw and vh and (b[0] < -2.0 or b[1] < -2.0 or b[2] > vw + 2.0 or b[3] > vh + 2.0):
            issues.append(f"Exported SVG legend '{lb['id']}' clipped outside viewBox [0,0,{vw:.1f},{vh:.1f}]: {b}")
        for tb in txt_boxes:
            if tb.get("in_legend"):
                continue
            # Check if an exported legend frame overlaps any tick label, axis label, title, or cell annotation!
            t = tb["bbox_pt"]
            ix0, iy0 = max(b[0] + 1.0, t[0] + 1.0), max(b[1] + 1.0, t[1] + 1.0)
            ix1, iy1 = min(b[2] - 1.0, t[2] - 1.0), min(b[3] - 1.0, t[3] - 1.0)
            if ix1 > ix0 and iy1 > iy0 and ((ix1 - ix0) * (iy1 - iy0) > 4.0):
                issues.append(
                    f"Exported SVG legend '{lb['id']}' overlaps rendered text '{tb['text']}' ({tb['gid']})"
                )

    return {
        "passed": len(issues) == 0,
        "actual_min_rendered_fontsize_pt": actual_min_pt,
        "svg_min_text_fontsize_pt": round(float(svg_min_pt), 2) if svg_min_pt is not None else None,
        "svg_legend_boxes_checked": len(leg_boxes),
        "svg_text_boxes_checked": len(txt_boxes),
        "renderer_bbox_elements_checked": ren_layout.get("checked_element_count", 0),
        "issues": issues[:25],
    }


def _verify_svg_legend_and_heatmap_accessibility(
    panels: list[dict[str, Any]],
    svg_scene: dict[str, Any] | None,
    plotted_label_lookup: dict[str, str] | None = None,
) -> tuple[bool, list[str]]:
    """Verify marker redundancy (including categorical scatter!), SVG legend<->series symbol equivalence, and heatmap WCAG contrast."""
    issues: list[str] = []
    redundant_verified = True
    groups_by_id = (svg_scene or {}).get("groups_by_id") or {}
    defs_paths = (svg_scene or {}).get("defs_paths") or {}
    text_boxes = (svg_scene or {}).get("text_boxes") or []
    rev_lookup: dict[str, list[str]] = {}
    for short_k, orig_v in (plotted_label_lookup or {}).items():
        rev_lookup.setdefault(str(orig_v), []).append(str(short_k))

    # Build legend label -> (marker_shape, color_hex) from ACTUAL exported SVG!
    svg_legend_entries: list[dict[str, Any]] = []
    if svg_scene and svg_scene.get("valid"):
        for gid, g_entry in groups_by_id.items():
            m_h = re.match(r"^(legend_\d+)_handle_(\d+)$", gid)
            if m_h:
                leg_prefix, h_idx = m_h.group(1), m_h.group(2)
                txt_gid = f"{leg_prefix}_text_{h_idx}"
                lbl_txt = next((tb["text"] for tb in text_boxes if tb["gid"] == txt_gid), "")
                mk_d, col_h, _ = _extract_group_marker_and_color(g_entry, defs_paths)
                svg_legend_entries.append({
                    "legend_id": leg_prefix,
                    "index": int(h_idx),
                    "label": lbl_txt,
                    "marker_path": mk_d,
                    "marker_shape": _classify_svg_marker_shape(mk_d),
                    "color_hex": col_h,
                })

    for p in panels:
        pid = p.get("panel_id", "?")
        p_idx = int(p.get("panel_index", 0))
        ptype = p.get("panel_type", "")
        cb = p.get("colorbar") or {}
        if cb.get("present"):
            cmap_low = str(cb.get("cmap", "")).lower()
            if cmap_low in BANNED_CMAPS or (cmap_low and cmap_low not in APPROVED_CONTINUOUS_CMAPS):
                issues.append(f"Panel {pid} uses non-perceptual/unapproved colormap '{cb.get('cmap')}'")

        # Check multi-group marker redundancy (including categorical scatter in `bivariate_ols_scatter`!)
        g_list = p.get("group_summaries") or p.get("categorical_legend_entries") or []
        if len(g_list) >= 2 and ptype != "cleveland_dot_ci":
            markers = {str(g.get("marker", "")) for g in g_list if g.get("marker")}
            if len(markers) < min(len(g_list), 4):
                redundant_verified = False
                issues.append(f"Panel {pid} lacks distinct marker redundancy across {len(g_list)} groups")

            # Cross-check ACTUAL exported SVG group markers vs legend markers by scale-invariant shape signature!
            if svg_scene and svg_scene.get("valid"):
                observed_svg_shapes: dict[str, tuple[str, str | None]] = {}
                for g in g_list:
                    gname = str(g["group"])
                    g_slug = _gid_slug(gname)
                    cand_gids = [
                        k for k in groups_by_id
                        if k == f"panel_{p_idx}_series_{g_slug}"
                        or k == f"panel_{p_idx}_est_{g_slug}"
                        or k.startswith(f"panel_{p_idx}_est_{g_slug}__")
                    ]
                    if cand_gids:
                        mk_d, col_h, _ = _extract_group_marker_and_color(groups_by_id[cand_gids[0]], defs_paths)
                        mk_shape = _classify_svg_marker_shape(mk_d)
                        observed_svg_shapes[gname] = (mk_shape, col_h)
                        aliases_for_g = [gname] + rev_lookup.get(gname, [])
                        if gname.lower().startswith("iris-"):
                            aliases_for_g.append(f"I. {gname[5:]}")
                        if gname.lower().startswith("species_"):
                            aliases_for_g.append(f"Sp. {gname[8:]}")
                        matching_legs = [
                            le for le in svg_legend_entries
                            if any(
                                re.search(rf"(?:^|\s|\[){re.escape(al)}(?:\s|\]|\(|$)", le["label"], re.IGNORECASE)
                                for al in aliases_for_g
                            )
                        ]
                        if matching_legs and mk_shape != "none" and matching_legs[0]["marker_shape"] != "none":
                            if matching_legs[0]["marker_shape"] != mk_shape:
                                redundant_verified = False
                                issues.append(
                                    f"Panel {pid} group '{gname}' plotted SVG marker shape '{mk_shape}' disagrees with legend '{matching_legs[0]['label']}' shape '{matching_legs[0]['marker_shape']}'!"
                                )
                            if (
                                matching_legs[0]["color_hex"]
                                and col_h
                                and col_h != "#FFFFFF"
                                and matching_legs[0]["color_hex"] != col_h
                            ):
                                redundant_verified = False
                                issues.append(
                                    f"Panel {pid} group '{gname}' plotted SVG color {col_h} disagrees with legend color {matching_legs[0]['color_hex']}!"
                                )

                non_null_shapes = {v[0] for v in observed_svg_shapes.values() if v[0] not in ("none", "empty")}
                if len(observed_svg_shapes) >= 2 and len(non_null_shapes) >= 1 and len(non_null_shapes) < min(len(observed_svg_shapes), 4):
                    redundant_verified = False
                    issues.append(f"Panel {pid} exported SVG reuses identical marker shapes {sorted(non_null_shapes)} across distinct groups!")

        # Check heatmap cell text WCAG luminance contrast directly from exported SVG!
        if ptype == "correlation_heatmap" and svg_scene and svg_scene.get("valid"):
            cmap_obj = matplotlib.colormaps["PuOr"]
            norm_obj = matplotlib.colors.Normalize(vmin=-1.0, vmax=1.0)
            hm_texts = [tb for tb in text_boxes if tb["gid"].startswith(f"panel_{p_idx}_hmcell_")]
            if not hm_texts:
                issues.append(f"Panel {pid} correlation heatmap has zero tagged cell text annotations in exported SVG")
            for tb in hm_texts:
                m_num = re.match(r"^([+-]?\d+(?:\.\d+)?)", tb["text"].replace("−", "-"))
                if m_num and tb.get("fill"):
                    val_f = float(m_num.group(1))
                    cr = _wcag_contrast_hex(tb["fill"], cmap_obj(norm_obj(val_f)))
                    if cr < 4.2:
                        issues.append(
                            f"Panel {pid} heatmap cell '{tb['gid']}' text ({tb['fill']} on r={val_f:.2f}) violates WCAG luminance contrast ({cr:.2f} < 4.2)"
                        )

    return (redundant_verified and len(issues) == 0), issues


def audit_color_accessibility(
    hex_colors: list[str],
    panels: list[dict[str, Any]] | None = None,
    svg_scene: dict[str, Any] | None = None,
    plotted_label_lookup: dict[str, str] | None = None,
) -> dict[str, Any]:
    redundancy_ok, cmap_issues = _verify_svg_legend_and_heatmap_accessibility(
        panels or [], svg_scene=svg_scene, plotted_label_lookup=plotted_label_lookup
    )
    unique_colors: list[str] = []
    for c in hex_colors:
        cu = str(c).upper()
        if cu not in unique_colors:
            unique_colors.append(cu)

    # Also include actual non-white group fill colors extracted from SVG series if present
    if svg_scene and svg_scene.get("valid"):
        for gid, ge in (svg_scene.get("groups_by_id") or {}).items():
            if "_series_" in gid:
                _, col_h, _ = _extract_group_marker_and_color(ge, svg_scene.get("defs_paths") or {})
                if col_h and col_h not in ("#FFFFFF", "#94A3B8") and col_h.startswith("#") and len(col_h) == 7:
                    if col_h not in unique_colors:
                        unique_colors.append(col_h)

    k = len(unique_colors)
    if k <= 1:
        bg_ok = True
        if k == 1:
            L0 = float(linear_rgb_to_lab(hex_to_linear_rgb(unique_colors[0]))[0])
            bg_ok = L0 <= 86.0
        return {
            "passed": bool(bg_ok and len(cmap_issues) == 0),
            "series_color_count": k,
            "min_grayscale_delta_L": None,
            "min_protanopia_delta_E": None,
            "min_deuteranopia_delta_E": None,
            "verified_marker_redundancy": redundancy_ok,
            "issues": cmap_issues,
        }

    lin_list = [hex_to_linear_rgb(c) for c in unique_colors]
    labs = [linear_rgb_to_lab(lin) for lin in lin_list]
    prot_labs = [linear_rgb_to_lab(PROTANOPIA_MAT @ lin) for lin in lin_list]
    deut_labs = [linear_rgb_to_lab(DEUTERANOPIA_MAT @ lin) for lin in lin_list]

    min_dl = float("inf")
    min_prot_de = float("inf")
    min_deut_de = float("inf")
    pairs_detail: list[dict[str, Any]] = []

    for i, j in itertools.combinations(range(k), 2):
        dl = float(abs(labs[i][0] - labs[j][0]))
        p_de = float(np.linalg.norm(prot_labs[i] - prot_labs[j]))
        d_de = float(np.linalg.norm(deut_labs[i] - deut_labs[j]))
        min_dl = min(min_dl, dl)
        min_prot_de = min(min_prot_de, p_de)
        min_deut_de = min(min_deut_de, d_de)
        pairs_detail.append({
            "pair": f"{unique_colors[i]} vs {unique_colors[j]}",
            "delta_L_star": round(dl, 2),
            "protanopia_delta_E": round(p_de, 2),
            "deuteranopia_delta_E": round(d_de, 2),
        })

    bg_contrast_ok = all(float(lab[0]) <= 86.0 for lab in labs)
    if not bg_contrast_ok:
        cmap_issues.append("One or more series colors exceed L*=86.0 against white paper")

    required_dl = 15.0 if k <= 4 else min(15.0, 52.0 / (k - 1))
    dl_ok = bool(min_dl >= required_dl or (k > 4 and redundancy_ok and min_dl >= 6.0))
    cvd_ok = bool(min_prot_de >= 12.0 and min_deut_de >= 12.0)

    return {
        "passed": bool(dl_ok and cvd_ok and bg_contrast_ok and redundancy_ok and len(cmap_issues) == 0),
        "series_color_count": k,
        "colors_checked": unique_colors,
        "luminance_L_star_values": {c: round(float(lab[0]), 2) for c, lab in zip(unique_colors, labs)},
        "required_min_grayscale_delta_L": round(required_dl, 2),
        "min_grayscale_delta_L": round(min_dl, 2),
        "min_protanopia_delta_E": round(min_prot_de, 2),
        "min_deuteranopia_delta_E": round(min_deut_de, 2),
        "verified_marker_redundancy": redundancy_ok,
        "white_background_contrast_ok": bg_contrast_ok,
        "issues": cmap_issues,
        "pairwise": pairs_detail,
    }


def audit_raster_canvas(png_path: Path, target_width_mm: float, min_dpi: int = 300) -> dict[str, Any]:
    if not png_path.is_file():
        return {"passed": False, "error": f"PNG missing: {png_path}"}
    with Image.open(png_path) as img:
        w_px, h_px = img.size
        dpi_meta = img.info.get("dpi", (0.0, 0.0))
        dpi_x = float(dpi_meta[0]) if dpi_meta and len(dpi_meta) >= 1 else 0.0
        dpi_y = float(dpi_meta[1]) if dpi_meta and len(dpi_meta) >= 2 else 0.0
        rgb = np.asarray(img.convert("RGB"), dtype=np.uint8)

    non_white = np.any(rgb < 248, axis=2)
    ink_ratio = float(np.mean(non_white))

    top_edge = float(np.mean(non_white[:2, :]))
    bot_edge = float(np.mean(non_white[-2:, :]))
    left_edge = float(np.mean(non_white[:, :2]))
    right_edge = float(np.mean(non_white[:, -2:]))
    max_border_ink = max(top_edge, bot_edge, left_edge, right_edge)

    physical_width_mm = round((w_px / dpi_x) * 25.4, 2) if dpi_x > 0 else None
    width_drift_mm = abs(physical_width_mm - target_width_mm) if physical_width_mm is not None else 999.0

    dpi_and_width_ok = bool(
        dpi_x >= min_dpi - 1.0
        and dpi_y >= min_dpi - 1.0
        and physical_width_mm is not None
        and width_drift_mm <= 1.5
    )
    non_blank_ok = bool(0.01 <= ink_ratio <= 0.88)
    margin_unclipped_ok = bool(max_border_ink <= 0.02)

    return {
        "passed": bool(dpi_and_width_ok and non_blank_ok and margin_unclipped_ok),
        "width_px": int(w_px),
        "height_px": int(h_px),
        "dpi_metadata": [round(dpi_x, 1), round(dpi_y, 1)],
        "rendered_physical_width_mm": physical_width_mm,
        "nominal_target_width_mm": target_width_mm,
        "width_drift_mm": round(width_drift_mm, 3) if physical_width_mm is not None else None,
        "ink_coverage_ratio": round(ink_ratio, 4),
        "max_outer_2px_border_ink_ratio": round(max_border_ink, 5),
        "checks": {
            "both_axes_dpi_and_width_ok": dpi_and_width_ok,
            "non_blank_canvas_ok": non_blank_ok,
            "edges_unclipped_ok": margin_unclipped_ok,
        },
    }


def audit_vector_exports(pdf_path: Path, svg_path: Path, target_width_mm: float | None = None) -> dict[str, Any]:
    """Gate 1: Verify embedded PDF font program streams (`/FontFile*`) + `/MediaBox` AND parseable SVG physical `width`."""
    issues: list[str] = []
    pdf_ok = False
    pdf_font_embedded = False
    pdf_no_type3 = False
    observed_pdf_fonts: list[str] = []
    pdf_width_mm: float | None = None

    if not pdf_path.is_file() or pdf_path.stat().st_size < 500:
        issues.append(f"PDF missing or empty: {pdf_path}")
    else:
        raw_pdf = pdf_path.read_bytes()
        pdf_ok = raw_pdf.startswith(b"%PDF-")
        pdf_no_type3 = (b"/Subtype /Type3" not in raw_pdf) and (b"/Subtype/Type3" not in raw_pdf)
        basefonts = re.findall(rb"/BaseFont\s*/([^\s/\[\]<>()]+)", raw_pdf)
        observed_pdf_fonts = sorted({bf.decode("latin-1", errors="ignore") for bf in basefonts})[:10]
        has_lastresort_fallback = any("lastresort" in bf.lower() for bf in observed_pdf_fonts)
        if has_lastresort_fallback:
            issues.append(f"PDF embeds OS LastResort missing-glyph fallback font: {observed_pdf_fonts}")
        # STRICT: require an actual embedded `/FontFile`, `/FontFile2`, or `/FontFile3` object reference + `stream`
        # (`/CIDFontType2` alone without `/FontFile*` is NOT evidence of an embedded font program!)
        has_fontfile_ref = bool(re.search(rb"/FontFile(?:2|3)?\s+\d+\s+\d+\s+R", raw_pdf))
        has_stream = b"stream" in raw_pdf and b"endstream" in raw_pdf
        pdf_font_embedded = bool(has_fontfile_ref and has_stream and len(observed_pdf_fonts) > 0 and not has_lastresort_fallback)

        mb = re.search(rb"/MediaBox\s*\[\s*([+-]?\d+(?:\.\d+)?)\s+([+-]?\d+(?:\.\d+)?)\s+([+-]?\d+(?:\.\d+)?)\s+([+-]?\d+(?:\.\d+)?)\s*\]", raw_pdf)
        if mb:
            w_pt = float(mb.group(3)) - float(mb.group(1))
            pdf_width_mm = round((w_pt / 72.0) * 25.4, 2)
            if target_width_mm is not None and abs(pdf_width_mm - target_width_mm) > 1.5:
                issues.append(f"PDF physical MediaBox width {pdf_width_mm} mm != target {target_width_mm} mm")
        elif target_width_mm is not None:
            issues.append("PDF lacks parseable /MediaBox for prescribed column width check")

        if not pdf_ok:
            issues.append("PDF file header invalid")
        if not pdf_font_embedded:
            issues.append("PDF lacks embedded TrueType/OpenType /FontFile2 or /FontFile3 font program streams")
        if not pdf_no_type3:
            issues.append("PDF contains Type 3 bitmapped font instead of TrueType Type 42")

    svg_xml_valid = False
    svg_text_count = 0
    svg_no_tofu = True
    svg_width_mm: float | None = None
    if not svg_path.is_file() or svg_path.stat().st_size < 300:
        issues.append(f"SVG missing or empty: {svg_path}")
    else:
        svg_txt = svg_path.read_text(encoding="utf-8", errors="replace")
        svg_no_tofu = ("\ufffd" not in svg_txt) and ("\u25a1" not in svg_txt)
        try:
            root = ET.fromstring(svg_txt)
            svg_xml_valid = root.tag.endswith("svg")
            svg_text_count = sum(1 for elem in root.iter() if elem.tag.endswith("text"))
            w_attr = root.attrib.get("width")
            svg_width_mm = _parse_svg_length_to_mm(w_attr)
            if svg_width_mm is not None:
                svg_width_mm = round(svg_width_mm, 2)
                if target_width_mm is not None and abs(svg_width_mm - target_width_mm) > 1.5:
                    issues.append(f"SVG physical width {svg_width_mm} mm != target {target_width_mm} mm")
            elif target_width_mm is not None:
                issues.append(f"SVG missing usable physical width attribute (got width={w_attr!r})")
        except ET.ParseError as exc:
            issues.append(f"SVG XML parse error: {exc}")
        if not svg_xml_valid:
            issues.append("SVG root XML element is not <svg>")
        if svg_text_count == 0:
            issues.append("SVG lacks editable <text> XML elements (check svg.fonttype='none')")
        if not svg_no_tofu:
            issues.append("Replacement/tofu box character detected in SVG text")

    return {
        "passed": len(issues) == 0,
        "pdf_bytes": pdf_path.stat().st_size if pdf_path.is_file() else 0,
        "svg_bytes": svg_path.stat().st_size if svg_path.is_file() else 0,
        "pdf_width_mm": pdf_width_mm,
        "svg_width_mm": svg_width_mm,
        "pdf_embedded_font_streams_detected": pdf_font_embedded,
        "observed_pdf_basefonts": observed_pdf_fonts,
        "pdf_truetype_no_type3": pdf_no_type3,
        "svg_xml_valid": svg_xml_valid,
        "svg_editable_text_node_count": svg_text_count,
        "svg_zero_tofu_chars": svg_no_tofu,
        "issues": issues,
    }


def _extract_svg_panel_frame_bounds(svg_scene: dict[str, Any], p_idx: int) -> tuple[float, float, float, float] | None:
    """Return `(svg_x_left, svg_x_right, svg_y_top, svg_y_bottom)` in SVG points for `panel_{p_idx}_frame`."""
    ge = (svg_scene.get("groups_by_id") or {}).get(f"panel_{p_idx}_frame")
    if not ge:
        return None
    _, _, pts = _extract_group_marker_and_color(ge, svg_scene.get("defs_paths") or {})
    if len(pts) < 3:
        return None
    xs = [c[0] for c in pts]
    ys = [c[1] for c in pts]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    if (x1 - x0) <= 2.0 or (y1 - y0) <= 2.0:
        return None
    return (x0, x1, y0, y1)


def _svg_x_to_data(svg_x: float, frame: tuple[float, float, float, float], xlim: list[float]) -> float:
    x0, x1, _, _ = frame
    return float(xlim[0] + ((svg_x - x0) / (x1 - x0)) * (xlim[1] - xlim[0]))


def _svg_y_to_data(svg_y: float, frame: tuple[float, float, float, float], ylim: list[float]) -> float:
    _, _, y_top, y_bot = frame
    return float(ylim[0] + ((y_bot - svg_y) / (y_bot - y_top)) * (ylim[1] - ylim[0]))


def _verify_svg_ci_segment(
    svg_scene: dict[str, Any],
    p_idx: int,
    slug: str,
    frame: tuple[float, float, float, float] | None,
    axis_lim: list[float] | None,
    orientation: str,
    expected_low: float | None,
    expected_high: float | None,
) -> list[str]:
    """Verify actual plotted SVG `<g id="panel_{p_idx}_ci_{slug}">` endpoints match SQL-recomputed `[low, high]`!"""
    errs: list[str] = []
    if not svg_scene.get("valid") or frame is None or not axis_lim or len(axis_lim) != 2:
        return errs
    gid = f"panel_{p_idx}_ci_{slug}"
    ge = (svg_scene.get("groups_by_id") or {}).get(gid)
    has_valid_exp = bool(
        expected_low is not None
        and expected_high is not None
        and (float(expected_high) - float(expected_low)) > 1e-15
    )
    if not has_valid_exp:
        if ge is not None:
            errs.append(f"Exported SVG drew unauthorized interval artist '{gid}' for singleton/undefined CI")
        return errs

    if ge is None:
        errs.append(f"Exported SVG missing required CI artist '{gid}' for expected [{expected_low:.4g}, {expected_high:.4g}]")
        return errs

    _, _, pts = _extract_group_marker_and_color(ge, svg_scene.get("defs_paths") or {})
    if len(pts) < 2:
        errs.append(f"Exported SVG CI artist '{gid}' has <2 path endpoints")
        return errs

    span = abs(float(axis_lim[1]) - float(axis_lim[0]))
    svg_tol = max(2.5e-3 * span, 1e-4)
    if orientation == "horizontal":
        data_vals = [_svg_x_to_data(pt[0], frame, axis_lim) for pt in pts]
    else:
        data_vals = [_svg_y_to_data(pt[1], frame, axis_lim) for pt in pts]
    plotted_lo, plotted_hi = min(data_vals), max(data_vals)
    if abs(plotted_lo - float(expected_low)) > svg_tol or abs(plotted_hi - float(expected_high)) > svg_tol:  # type: ignore[arg-type]
        errs.append(
            f"Exported SVG CI '{gid}' plotted [{plotted_lo:.5f}, {plotted_hi:.5f}] != source [{expected_low:.5f}, {expected_high:.5f}]"
        )
    return errs


def reconcile_data_fidelity(
    manifest: dict[str, Any],
    data_override: Path | None = None,
    svg_scene: dict[str, Any] | None = None,
    plan_required_features: list[str] | None = None,
) -> dict[str, Any]:
    """Gate 5: Reload source independently, check plan/source feature coverage, AND verify plotted SVG marks & CIs!"""
    src_info = manifest["source_provenance"]
    src_path = data_override or Path(src_info["source_path"])
    mismatches: list[str] = []

    if not src_path.is_file():
        return {"passed": False, "panels_verified": 0, "mismatches": [f"Source file missing: {src_path}"]}

    actual_sha = sha256_file(src_path)
    recorded_sha = src_info.get("source_sha256")
    if recorded_sha and actual_sha != recorded_sha:
        mismatches.append(f"Source SHA-256 mismatch: recorded={recorded_sha[:16]}... vs actual={actual_sha[:16]}...")

    raw_df, prov = load_scientific_dataset(
        src_path,
        table=src_info.get("selected_table") if src_info.get("selected_table") != "custom_sql_query" else None,
        sql=src_info.get("executed_sql"),
    )
    clean_df, indep_audit = profile_and_clean_dataframe(
        raw_df, prov, dedup_policy=src_info.get("dedup_policy", "preserve_and_flag")
    )
    indep_roles = indep_audit["role_summary"]
    indep_cont = list(indep_roles["continuous_feature_columns"])
    indep_prog = list(indep_roles["ordered_progression_columns"])
    indep_pure_cont = [c for c in indep_cont if c not in indep_prog] or indep_cont

    req_feats = list(plan_required_features or manifest.get("required_features") or [])

    panel_checks: list[dict[str, Any]] = []
    tol = 1e-5
    panels = manifest.get("panels", [])
    if not panels:
        mismatches.append("Manifest contains zero rendered panels")

    svg_ok = bool(svg_scene and svg_scene.get("valid"))
    text_boxes = (svg_scene or {}).get("text_boxes") or []
    groups_by_id = (svg_scene or {}).get("groups_by_id") or {}

    for idx_fallback, p in enumerate(panels):
        pid = p.get("panel_id", "?")
        p_idx = int(p.get("panel_index", idx_fallback))
        ptype = p.get("panel_type", "unknown")
        max_diff = 0.0
        frame = _extract_svg_panel_frame_bounds(svg_scene, p_idx) if svg_ok else None  # type: ignore[arg-type]

        if p.get("zero_baseline_required"):
            if ptype == "cleveland_category_counts":
                xlim = p.get("xlim")
                if not (isinstance(xlim, list) and len(xlim) == 2 and abs(float(xlim[0])) <= 1e-7):
                    mismatches.append(f"Panel {pid} ({ptype}) horizontal count axis xlim={xlim} violates 0.0 baseline!")
            else:
                ylim = p.get("ylim")
                if not (isinstance(ylim, list) and len(ylim) == 2 and abs(float(ylim[0])) <= 1e-7):
                    mismatches.append(f"Panel {pid} ({ptype}) vertical axis ylim={ylim} violates 0.0 baseline!")

        if ptype in ("raincloud_grouped_comparison", "cleveland_dot_ci"):
            gcol = p["x_col"] if ptype == "raincloud_grouped_comparison" else p["y_col"]
            ycol = p["y_col"] if ptype == "raincloud_grouped_comparison" else p["x_col"]
            sub = clean_df[[gcol, ycol]].dropna()
            gs_str = sub[gcol].astype(str)
            expected_groups = set(gs_str.unique())
            listed_groups = {str(gs["group"]) for gs in p.get("group_summaries", []) if int(gs.get("n", 0)) > 0}
            if expected_groups != listed_groups:
                mismatches.append(f"Panel {pid} group coverage mismatch: source={sorted(expected_groups)} vs manifest={sorted(listed_groups)}")
            n_sum = 0
            orient = "vertical" if ptype == "raincloud_grouped_comparison" else "horizontal"
            ax_lim = p.get("ylim") if orient == "vertical" else p.get("xlim")
            for gs in p.get("group_summaries", []):
                gname = str(gs["group"])
                vals = sub.loc[gs_str == gname, ycol].to_numpy(dtype=float)
                rec = compute_series_stats(vals)
                n_sum += rec["n"]
                if rec["n"] != int(gs["n"]):
                    mismatches.append(f"Panel {pid} group '{gname}' n mismatch: manifest={gs['n']} vs source={rec['n']}")
                for metric in ("mean", "sd", "ci95_low", "ci95_high", "median", "q1", "q3", "min", "max"):
                    rv, mv = rec.get(metric), gs.get(metric)
                    if rv is None and mv is None:
                        continue
                    if (rv is None) != (mv is None):
                        mismatches.append(f"Panel {pid} group '{gname}' {metric} nullability mismatch: {mv} vs {rv}")
                    else:
                        diff = abs(float(rv) - float(mv))  # type: ignore[arg-type]
                        max_diff = max(max_diff, diff)
                        if diff > tol:
                            mismatches.append(f"Panel {pid} group '{gname}' {metric} mismatch: manifest={mv} vs source={rv}")
                if svg_ok:
                    mismatches.extend(_verify_svg_ci_segment(
                        svg_scene, p_idx, _gid_slug(gname), frame, ax_lim, orient,  # type: ignore[arg-type]
                        rec["ci95_low"] if rec["n"] >= 2 else None,
                        rec["ci95_high"] if rec["n"] >= 2 else None,
                    ))
            if n_sum != int(p.get("n_analyzed", p.get("n_plotted", -1))):
                mismatches.append(f"Panel {pid} n_analyzed mismatch: {p.get('n_analyzed')} vs {n_sum}")

        elif ptype == "standardized_zscore_profile":
            gcol = p["group_col"]
            feats = list(p.get("features", []))
            # INDEPENDENT COVERAGE CHECK: never trust manifest's feature list alone!
            expected_z_feats = set(req_feats) if req_feats else set(indep_pure_cont)
            if set(feats) != expected_z_feats:
                mismatches.append(
                    f"Panel {pid} Z-profile missing required continuous features! Rendered={sorted(feats)} vs source/plan={sorted(expected_z_feats)}"
                )
            if svg_ok:
                svg_yticks = [tb for tb in text_boxes if tb["gid"].startswith(f"panel_{p_idx}_ytick_")]
                if len(svg_yticks) != len(expected_z_feats):
                    mismatches.append(
                        f"Panel {pid} exported SVG rendered {len(svg_yticks)} feature y-ticks != expected {len(expected_z_feats)} features"
                    )

            valid_g = clean_df[gcol].notna()
            if int(valid_g.sum()) != int(p.get("n_analyzed", -1)):
                mismatches.append(f"Panel {pid} Z-profile n_analyzed mismatch: {p.get('n_analyzed')} vs {int(valid_g.sum())}")
            expected_groups_z = set(clean_df.loc[valid_g, gcol].astype(str).unique())
            listed_groups_z = {str(gs["group"]) for gs in p.get("group_summaries", [])}
            if expected_groups_z != listed_groups_z:
                mismatches.append(f"Panel {pid} Z-profile group mismatch: {sorted(listed_groups_z)} vs {sorted(expected_groups_z)}")

            z_src = pd.DataFrame(index=clean_df.loc[valid_g].index)
            man_pooled = p.get("pooled_standardization_params") or {}
            for feat in feats:
                if feat not in clean_df.columns:
                    mismatches.append(f"Panel {pid} unknown feature '{feat}'")
                    continue
                s = clean_df.loc[valid_g, feat].astype(float)
                pm_rec = float(s.mean()) if s.notna().any() else 0.0
                sd_rec = float(s.std(ddof=1)) if int(s.notna().sum()) >= 2 else 1.0
                mp = man_pooled.get(feat) or {}
                if mp.get("pooled_mean") is not None and abs(pm_rec - float(mp["pooled_mean"])) > tol:
                    mismatches.append(f"Panel {pid} pooled_mean mismatch on {feat}")
                if mp.get("pooled_sd") is not None and abs(sd_rec - float(mp["pooled_sd"])) > tol:
                    mismatches.append(f"Panel {pid} pooled_sd mismatch on {feat}")
                z_src[feat] = (s - pm_rec) / (sd_rec if (np.isfinite(sd_rec) and sd_rec > 1e-12) else 1.0)
            z_src[gcol] = clean_df.loc[valid_g, gcol].astype(str)

            for gs in p.get("group_summaries", []):
                gname = str(gs["group"])
                if gs.get("connected_across_features"):
                    mismatches.append(f"Panel {pid} Z-profile connects unordered features across '{gname}'")
                sub_g = z_src.loc[z_src[gcol] == gname]
                if len(sub_g) != int(gs["n"]):
                    mismatches.append(f"Panel {pid} Z-profile group '{gname}' n mismatch")
                fz_details = gs.get("feature_z_summaries") or {}
                fz_map = gs.get("feature_z_means") or {}
                for feat in [f for f in feats if f in z_src.columns]:
                    vals_f = sub_g[feat].dropna().to_numpy(dtype=float)
                    rec_z = compute_series_stats(vals_f)
                    man_m = fz_map.get(feat)
                    if rec_z["mean"] is None and man_m is None:
                        continue
                    if (rec_z["mean"] is None) != (man_m is None):
                        mismatches.append(f"Panel {pid} Z-mean nullability mismatch on {gname}.{feat}")
                    else:
                        diff = abs(float(rec_z["mean"]) - float(man_m))  # type: ignore[arg-type]
                        max_diff = max(max_diff, diff)
                        if diff > tol:
                            mismatches.append(f"Panel {pid} Z-mean mismatch on {gname}.{feat}: diff={diff}")
                    det = fz_details.get(feat) or {}
                    exp_lo = rec_z["ci95_low"] if (rec_z["n"] >= 2 and rec_z["sd"] is not None and rec_z["sd"] > 1e-12) else None
                    exp_hi = rec_z["ci95_high"] if (rec_z["n"] >= 2 and rec_z["sd"] is not None and rec_z["sd"] > 1e-12) else None
                    # Check BOTH CI endpoints in manifest AND in exported SVG!
                    for ci_k, exp_v in (("z_ci95_low", exp_lo), ("z_ci95_high", exp_hi)):
                        mv_ci = det.get(ci_k)
                        if (exp_v is None) != (mv_ci is None):
                            mismatches.append(f"Panel {pid} {ci_k} nullability mismatch on {gname}.{feat}: {mv_ci} vs {exp_v}")
                        elif exp_v is not None and mv_ci is not None:
                            diff_ci = abs(float(exp_v) - float(mv_ci))
                            max_diff = max(max_diff, diff_ci)
                            if diff_ci > tol:
                                mismatches.append(f"Panel {pid} {ci_k} mismatch on {gname}.{feat}: diff={diff_ci}")
                    if svg_ok:
                        mismatches.extend(_verify_svg_ci_segment(
                            svg_scene, p_idx, f"{_gid_slug(gname)}__{_gid_slug(feat)}",  # type: ignore[arg-type]
                            frame, p.get("xlim"), "horizontal", exp_lo, exp_hi,
                        ))

        elif ptype == "bivariate_ols_scatter":
            xcol, ycol = p["x_col"], p["y_col"]
            ccol = p.get("color_col_used")
            cols = [xcol, ycol, ccol] if (ccol and ccol in clean_df.columns) else [xcol, ycol]
            sub = clean_df[cols].dropna()
            if len(sub) != int(p.get("n_analyzed", -1)):
                mismatches.append(f"Panel {pid} scatter n mismatch: {p.get('n_analyzed')} vs {len(sub)}")
            xv = sub[xcol].to_numpy(dtype=float)
            yv = sub[ycol].to_numpy(dtype=float)
            rec_y = compute_series_stats(yv)
            for metric in ("mean", "median", "min", "max"):
                if rec_y.get(metric) is not None and p["y_summary"].get(metric) is not None:
                    diff = abs(float(rec_y[metric]) - float(p["y_summary"][metric]))
                    max_diff = max(max_diff, diff)
                    if diff > tol:
                        mismatches.append(f"Panel {pid} y.{metric} mismatch: diff={diff}")
            if xv.size >= 4 and np.std(xv) > 0 and np.std(yv) > 0:
                lr = stats.linregress(xv, yv)
                diff_r = abs(float(lr.rvalue) - float(p["statistical_tests"]["pearson_r"]))
                max_diff = max(max_diff, diff_r)
                if diff_r > tol:
                    mismatches.append(f"Panel {pid} Pearson r mismatch: diff={diff_r}")
                if p.get("ols_slope") is not None:
                    diff_sl = abs(float(lr.slope) - float(p["ols_slope"]))
                    max_diff = max(max_diff, diff_sl)
                    if diff_sl > tol:
                        mismatches.append(f"Panel {pid} OLS slope mismatch: diff={diff_sl}")
            cb = p.get("colorbar", {})
            if cb.get("present") and cb.get("column") in sub.columns:
                cv = sub[cb["column"]].to_numpy(dtype=float)
                diff_cb = max(abs(float(np.min(cv)) - float(cb["vmin"])), abs(float(np.max(cv)) - float(cb["vmax"])))
                max_diff = max(max_diff, diff_cb)
                if diff_cb > tol:
                    mismatches.append(f"Panel {pid} colorbar [vmin, vmax] mismatch: diff={diff_cb}")

        elif ptype in ("cross_sectional_stratum_points", "ordered_progression_ribbon"):
            xcol, ycol = p["x_col"], p["y_col"]
            gcol_t = p.get("group_col")
            cols_t = [gcol_t, xcol, ycol] if (gcol_t and gcol_t in clean_df.columns) else [xcol, ycol]
            sub = clean_df[cols_t].dropna()
            if len(sub) != int(p.get("n_analyzed", -1)):
                mismatches.append(f"Panel {pid} stratum/progression n mismatch: {p.get('n_analyzed')} vs {len(sub)}")
            if not sub.empty and p.get("y_summary", {}).get("mean") is not None:
                rec_y = compute_series_stats(sub[ycol].to_numpy(dtype=float))
                diff_m = abs(float(rec_y["mean"]) - float(p["y_summary"]["mean"]))
                max_diff = max(max_diff, diff_m)
                if diff_m > tol:
                    mismatches.append(f"Panel {pid} stratum y mean mismatch: diff={diff_m}")

            if ptype == "cross_sectional_stratum_points":
                if p.get("interpolating_lines_drawn") or p.get("interpolating_ribbons_drawn"):
                    mismatches.append(f"Panel {pid} cross-sectional strata MUST NOT draw interpolating lines or ribbons across cohorts!")
                if svg_ok:
                    bad_interp = [
                        k for k in groups_by_id
                        if k.startswith(f"panel_{p_idx}_ribbon_") or k.startswith(f"panel_{p_idx}_interp_")
                    ]
                    if bad_interp:
                        mismatches.append(f"Panel {pid} exported SVG contains forbidden cross-cohort interpolation artists: {bad_interp}")

            # Recompute EVERY regular and singleton stratum node directly from `sub`!
            nodes = p.get("stratum_node_summaries") or []
            if not gcol_t and p.get("x_scale") == "discrete_ordered_strata" and not sub.empty:
                bx = sub[xcol].to_numpy(dtype=float)
                by = sub[ycol].to_numpy(dtype=float)
                u_bx = np.sort(np.unique(bx))
                if len(nodes) != int(u_bx.size):
                    mismatches.append(f"Panel {pid} stratum count {len(nodes)} != source distinct strata {u_bx.size}")
                for ux, nd in zip(u_bx, nodes):
                    rec_nd = compute_series_stats(by[bx == ux])
                    if rec_nd["n"] != int(nd["n"]):
                        mismatches.append(f"Panel {pid} stratum x={ux} n mismatch: {nd['n']} vs {rec_nd['n']}")
                    diff_nm = abs(float(rec_nd["mean"]) - float(nd["mean"]))
                    max_diff = max(max_diff, diff_nm)
                    if diff_nm > tol:
                        mismatches.append(f"Panel {pid} stratum x={ux} mean mismatch: diff={diff_nm}")
                    exp_lo = rec_nd["ci95_low"] if (rec_nd["n"] >= 2 and rec_nd["sd"] is not None and rec_nd["sd"] > 1e-12) else None
                    exp_hi = rec_nd["ci95_high"] if (rec_nd["n"] >= 2 and rec_nd["sd"] is not None and rec_nd["sd"] > 1e-12) else None
                    for ck, ev in (("ci95_low", exp_lo), ("ci95_high", exp_hi)):
                        mv = nd.get(ck)
                        if (ev is None) != (mv is None):
                            mismatches.append(f"Panel {pid} stratum x={ux} {ck} nullability mismatch: {mv} vs {ev}")
                        elif ev is not None and mv is not None:
                            dc = abs(float(ev) - float(mv))
                            max_diff = max(max_diff, dc)
                            if dc > tol:
                                mismatches.append(f"Panel {pid} stratum x={ux} {ck} mismatch: diff={dc}")
                    if svg_ok:
                        raw_lbl = f"{int(ux)}" if float(ux).is_integer() else f"{ux:g}"
                        mismatches.extend(_verify_svg_ci_segment(
                            svg_scene, p_idx, f"age_{_gid_slug(raw_lbl)}",  # type: ignore[arg-type]
                            frame, p.get("ylim"), "vertical", exp_lo, exp_hi,
                        ))
            else:
                for node in nodes:
                    if int(node.get("n", 0)) < 2 and (node.get("ci95_low") is not None or node.get("ci95_high") is not None):
                        mismatches.append(f"Panel {pid} singleton stratum node {node} has non-null 95% CI!")

        elif ptype == "target_distribution_diagnostic":
            ycol = p["y_col"]
            yv = clean_df[ycol].dropna().to_numpy(dtype=float)
            rec_y = compute_series_stats(yv)
            if rec_y["n"] != int(p.get("n_analyzed", -1)):
                mismatches.append(f"Panel {pid} distribution n mismatch")
            for metric in ("mean", "sd", "median", "q1", "q3", "min", "max"):
                rv, mv = rec_y.get(metric), p["y_summary"].get(metric)
                if rv is not None and mv is not None:
                    diff = abs(float(rv) - float(mv))
                    max_diff = max(max_diff, diff)
                    if diff > tol:
                        mismatches.append(f"Panel {pid} {metric} mismatch: diff={diff}")

        elif ptype == "normal_qq_diagnostic":
            ycol = p["y_col"]
            yv = clean_df[ycol].dropna().to_numpy(dtype=float)
            yv = yv[np.isfinite(yv)]
            if int(yv.size) != int(p.get("n_analyzed", -1)):
                mismatches.append(f"Panel {pid} Q-Q n mismatch: {p.get('n_analyzed')} vs {yv.size}")
            can_qq = bool(yv.size >= 3 and np.std(yv, ddof=1) > 1e-12)
            if bool(p.get("qq_available", True)) != can_qq:
                mismatches.append(f"Panel {pid} Q-Q availability flag {p.get('qq_available')} != expected {can_qq}")
            if can_qq and p.get("qq_r") is not None:
                _, (sl, _, r_qq) = stats.probplot(yv, dist="norm")
                diff_q = max(abs(float(r_qq) - float(p["qq_r"])), abs(float(sl) - float(p["qq_slope"])))
                max_diff = max(max_diff, diff_q)
                if diff_q > tol:
                    mismatches.append(f"Panel {pid} Q-Q fit mismatch: diff={diff_q}")
            elif not can_qq and p.get("x_scale") == "theoretical_normal_quantiles":
                mismatches.append(f"Panel {pid} degenerate sample must not plot indices as theoretical normal quantiles!")

        elif ptype == "predictor_association_forest":
            tcol = p["target_col"]
            expected_preds = [c for c in indep_cont if c != tcol and clean_df[[c, tcol]].dropna().shape[0] >= 4 and np.std(clean_df[c].dropna()) > 1e-15]
            listed_preds = p.get("predictors", [])
            if len(expected_preds) <= 12 and {r["feature"] for r in listed_preds} != set(expected_preds):
                mismatches.append(
                    f"Panel {pid} predictor coverage mismatch: rendered={sorted(r['feature'] for r in listed_preds)} vs source={sorted(expected_preds)}"
                )
            # Recompute correlations, BOTH Fisher-z & Bonett-Wright 95% CIs, AND Holm-adjusted p-values!
            recomp_ps: dict[str, float] = {}
            recomp_vals: dict[str, dict[str, Any]] = {}
            for fcol in expected_preds:
                sub_f = clean_df[[fcol, tcol]].dropna()
                nf = int(len(sub_f))
                xv = sub_f[fcol].to_numpy(dtype=float)
                yv = sub_f[tcol].to_numpy(dtype=float)
                rs, ps = stats.spearmanr(xv, yv)
                rp, pp = stats.pearsonr(xv, yv)
                recomp_ps[fcol] = float(ps)
                recomp_vals[fcol] = {
                    "n": nf,
                    "rs": float(rs),
                    "rp": float(rp),
                    "ci_s": _bonett_wright_ci(float(rs), nf),
                    "ci_p": _fisher_z_ci(float(rp), nf),
                }
            ordered_fcols = list(recomp_ps.keys())
            holm_map = dict(zip(ordered_fcols, _holm_adjust_optional([recomp_ps[c] for c in ordered_fcols])))

            for pred in listed_preds:
                fcol = pred["feature"]
                if fcol not in recomp_vals:
                    mismatches.append(f"Panel {pid} unexpected predictor '{fcol}'")
                    continue
                rv = recomp_vals[fcol]
                if rv["n"] != int(pred["n"]):
                    mismatches.append(f"Panel {pid} forest predictor '{fcol}' paired n mismatch: {pred['n']} vs {rv['n']}")
                diff = max(abs(rv["rs"] - float(pred["spearman_rho"])), abs(rv["rp"] - float(pred["pearson_r"])))
                max_diff = max(max_diff, diff)
                if diff > 1e-4:
                    mismatches.append(f"Panel {pid} forest correlation mismatch on '{fcol}': diff={diff}")
                if rv["ci_s"] and pred.get("spearman_ci95"):
                    d_cis = max(abs(rv["ci_s"][0] - float(pred["spearman_ci95"][0])), abs(rv["ci_s"][1] - float(pred["spearman_ci95"][1])))
                    max_diff = max(max_diff, d_cis)
                    if d_cis > 2e-4:
                        mismatches.append(f"Panel {pid} forest Spearman CI mismatch on '{fcol}': diff={d_cis}")
                if rv["ci_p"] and pred.get("pearson_ci95"):
                    d_cip = max(abs(rv["ci_p"][0] - float(pred["pearson_ci95"][0])), abs(rv["ci_p"][1] - float(pred["pearson_ci95"][1])))
                    max_diff = max(max_diff, d_cip)
                    if d_cip > 2e-4:
                        mismatches.append(f"Panel {pid} forest Pearson CI mismatch on '{fcol}': diff={d_cip}")
                exp_holm = holm_map.get(fcol)
                if exp_holm is not None and pred.get("p_holm_adjusted") is not None:
                    if abs(float(exp_holm) - float(pred["p_holm_adjusted"])) > max(1e-5, 1e-3 * float(exp_holm)):
                        mismatches.append(f"Panel {pid} forest Holm p mismatch on '{fcol}'")
                if svg_ok and rv["ci_s"] and rv["ci_p"]:
                    f_slug = _gid_slug(fcol)
                    mismatches.extend(_verify_svg_ci_segment(
                        svg_scene, p_idx, f"spearman__{f_slug}", frame, p.get("xlim"), "horizontal", rv["ci_s"][0], rv["ci_s"][1],  # type: ignore[arg-type]
                    ))
                    mismatches.extend(_verify_svg_ci_segment(
                        svg_scene, p_idx, f"pearson__{f_slug}", frame, p.get("xlim"), "horizontal", rv["ci_p"][0], rv["ci_p"][1],  # type: ignore[arg-type]
                    ))

        elif ptype == "adjusted_hc3_coefficient_forest":
            tcol = p["target_col"]
            terms = p.get("adjusted_terms") or []
            if not terms:
                mismatches.append(f"Panel {pid} adjusted HC3 forest has zero terms")
            if svg_ok:
                for tr in terms:
                    f_slug = _gid_slug(tr["feature"])
                    ci_adj = tr.get("standardized_ci95_hc3")
                    mismatches.extend(_verify_svg_ci_segment(
                        svg_scene, p_idx, f"hc3__{f_slug}", frame, p.get("xlim"), "horizontal",  # type: ignore[arg-type]
                        ci_adj[0] if ci_adj else None, ci_adj[1] if ci_adj else None,
                    ))

        elif ptype == "correlation_heatmap":
            cols_h = list(p.get("columns", []))
            expected_hm_cols = req_feats if req_feats else indep_cont[:24]
            if set(cols_h) != set(expected_hm_cols):
                mismatches.append(
                    f"Panel {pid} heatmap feature coverage mismatch: rendered={sorted(cols_h)} vs source/plan={sorted(expected_hm_cols)}"
                )
            sub_h = clean_df[cols_h].replace([np.inf,-np.inf],np.nan).dropna()
            if len(sub_h)!=int(p.get("n_analyzed",-1)) or p.get("excluded_incomplete_n")!=len(clean_df)-len(sub_h):
                mismatches.append(f"Panel {pid} heatmap complete or excluded row count is incorrect")
            method=p.get("corr_method","pearson")
            m_dim=len(cols_h)
            rec_mat=sub_h.corr(method=method,min_periods=3).to_numpy(dtype=float,copy=True)
            pvals=[]
            for i,col in enumerate(cols_h):
                u=sub_h[col].to_numpy(dtype=float)
                if u.size<3 or np.min(u)==np.max(u):
                    rec_mat[i,:]=np.nan
                    rec_mat[:,i]=np.nan
                for j in range(i):
                    v=sub_h[cols_h[j]].to_numpy(dtype=float)
                    if len(u)<3 or np.min(u)==np.max(u) or np.min(v)==np.max(v):
                        continue
                    corr,pv=(stats.spearmanr(u,v) if method=="spearman" else stats.pearsonr(u,v))
                    if math.isfinite(float(pv)):
                        pvals.append((pv,i,j))
            holm=np.full((m_dim,m_dim),np.nan)
            running=0.0
            for rank,(prob,i,j) in enumerate(sorted(pvals)):
                running=min(1.,max(running,float(prob)*(len(pvals)-rank)))
                holm[i,j]=holm[j,i]=running
            reported=np.asarray(p.get("p_holm_matrix",[]),dtype=float)
            if (len(pvals)!=p.get("holm_family_size") or reported.shape!=holm.shape or
                    not np.allclose(reported,holm,equal_nan=True,atol=1e-12,rtol=1e-8)):
                mismatches.append(f"Panel {pid} heatmap Holm family or adjusted p values disagree with source")
            man_mat=np.asarray(p.get("corr_matrix",[]),dtype=float)
            if rec_mat.shape!=man_mat.shape:
                mismatches.append(f"Panel {pid} heatmap matrix shape mismatch")
            else:
                if not np.array_equal(np.isnan(rec_mat),np.isnan(man_mat)):
                    mismatches.append(f"Panel {pid} heatmap undefined/finite mask changed")
                if not np.allclose(rec_mat,man_mat,rtol=1e-6,atol=1e-6,equal_nan=True):
                    mismatches.append(f"Panel {pid} heatmap correlation matrix discrepancy")
                finite=np.isfinite(rec_mat)&np.isfinite(man_mat)
                if finite.any():
                    max_diff=max(max_diff,float(np.max(np.abs(rec_mat[finite]-man_mat[finite]))))
                if svg_ok:
                    disp_mode=p.get("display_mode","full_square")
                    hm_map={tb["gid"]:tb["text"] for tb in text_boxes if tb["gid"].startswith(f"panel_{p_idx}_hmcell_")}
                    for i in range(m_dim):
                        for j in range(m_dim):
                            if disp_mode=="lower_triangle_with_diagonal" and j>i:
                                continue
                            cell=f"panel_{p_idx}_hmcell_{i}_{j}"
                            actual=hm_map.get(cell,"").replace("−","-").strip()
                            value=rec_mat[i,j]
                            adjusted=holm[i,j]
                            marker=""
                            if p.get("stars_drawn_in_cells") and np.isfinite(adjusted):
                                marker="***" if adjusted<.001 else "**" if adjusted<.01 else "*" if adjusted<.05 else ""
                            if not np.isfinite(value):
                                valid=actual=="NA"
                            else:
                                text=re.fullmatch(r"([+-]?\d+\.\d{2})([*]{0,3})",actual)
                                valid=text and abs(float(text[1])-value)<=.00500001 and text[2]==marker
                            if not valid:
                                mismatches.append(f"Panel {pid} exported SVG heatmap cell {cell}: value or stars inconsistent with source")
            cb = p.get("colorbar", {})
            if cb.get("vmin") != -1.0 or cb.get("vmax") != 1.0:
                mismatches.append(f"Panel {pid} correlation heatmap colorbar must be anchored at [-1.0, 1.0]")

        elif ptype == "cleveland_category_counts":
            xcol = p["x_col"]
            vc = clean_df[xcol].dropna().astype(str).value_counts().to_dict()
            man_vc = {str(k): int(v) for k, v in (p.get("category_counts") or {}).items()}
            if vc != man_vc:
                mismatches.append(f"Panel {pid} category count mismatch: source={vc} vs manifest={man_vc}")

        else:
            mismatches.append(f"Panel {pid} has unhandled/unverified panel_type '{ptype}'")

        panel_checks.append({
            "panel_id": pid,
            "panel_type": ptype,
            "n_verified": int(p.get("n_analyzed", p.get("n_plotted", 0))),
            "svg_marks_verified": svg_ok,
            "max_numeric_discrepancy": round(max_diff, 9),
        })

    return {
        "passed": len(mismatches) == 0,
        "source_sha256_verified": bool(not recorded_sha or actual_sha == recorded_sha),
        "svg_mark_level_verified": svg_ok,
        "panels_verified": len(panel_checks),
        "panel_reconciliation": panel_checks,
        "mismatches": mismatches[:30],
    }


def audit_caption_completeness(caption_path: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    """Gate 6: Validate EACH `### Panel (...)` section separately for its own N, units, marks, test, and manifest path."""
    if not caption_path.is_file():
        return {"passed": False, "missing_elements": ["caption_file_missing"]}
    txt = caption_path.read_text(encoding="utf-8", errors="replace")
    panels = manifest.get("panels", [])
    manifest_filename = Path(manifest["exported_files"]["manifest"]).name

    # Parse `### Panel (a)` sections so a number in Panel (a) NEVER falsely passes Panel (d)!
    panel_sections: dict[str, str] = {}
    parts = re.split(r"^###\s+Panel\s+(\([^\)\n]+\))\s*$", txt, flags=re.MULTILINE)
    for i in range(1, len(parts) - 1, 2):
        pid_hdr = parts[i].strip()
        sec_body = parts[i + 1].split("\n## ")[0]
        panel_sections[pid_hdr] = sec_body

    per_panel_failures: list[str] = []
    for p in panels:
        pid = str(p.get("panel_id") or "(a)")
        ptype = str(p.get("panel_type"))
        n_exp = p.get("n_analyzed")
        sec = panel_sections.get(pid)
        if not sec:
            per_panel_failures.append(f"{pid}:missing_dedicated_panel_section")
            continue
        if n_exp is not None:
            has_own_n = (f"N = {n_exp}" in sec) or (f"n = {n_exp}" in sec) or (f"max N = {n_exp}" in sec)
            if not has_own_n:
                per_panel_failures.append(f"{pid}:missing_own_population_N={n_exp}")
        if ptype=="correlation_heatmap" and p.get("unavailable_columns") and "NA indicates" not in sec:
            per_panel_failures.append(f"{pid}:missing_undefined_correlation_note")
        if "unit:" not in sec.lower() and "单位" not in sec:
            per_panel_failures.append(f"{pid}:missing_unit_declaration")
        if manifest_filename not in sec:
            per_panel_failures.append(f"{pid}:missing_actual_manifest_reference({manifest_filename})")
        if ptype in ("raincloud_grouped_comparison", "bivariate_ols_scatter", "cross_sectional_stratum_points", "ordered_progression_ribbon", "predictor_association_forest", "adjusted_hc3_coefficient_forest"):
            if not any(tok in sec for tok in ("95%", "Holm", "unavailable")):
                per_panel_failures.append(f"{pid}:missing_interval_or_correction_basis")
        if ptype == "normal_qq_diagnostic" and not p.get("qq_available", True):
            if "unavailable" not in sec.lower():
                per_panel_failures.append(f"{pid}:unavailable_qq_not_disclosed_in_caption")

    checks = {
        "every_panel_has_valid_separate_section": len(per_panel_failures) == 0,
        "references_actual_manifest_filename": manifest_filename in txt,
        "has_error_bar_or_baseline_definition": ("95%" in txt) or ("置信" in txt) or ("zero baseline" in txt.lower()),
        "has_adapted_palette_and_fixed_width_spec": ("Okabe-Ito" in txt or "Adapted" in txt) and ("DPI" in txt) and ("mm" in txt),
        "zero_tofu_chars": ("\ufffd" not in txt) and ("\u25a1" not in txt),
    }
    missing = [k for k, ok in checks.items() if not ok] + per_panel_failures
    return {
        "passed": len(missing) == 0,
        "panels_validated_separately": len(panel_sections),
        "checks": checks,
        "missing_elements": missing,
    }


def _compare_panel_numeric_parity(orig_p: dict[str, Any], rep_p: dict[str, Any], tol: float = 1e-5) -> list[str]:
    issues: list[str] = []
    pid = orig_p.get("panel_id", "?")
    ptype = orig_p.get("panel_type")
    if ptype in ("raincloud_grouped_comparison", "cleveland_dot_ci"):
        og = orig_p.get("group_summaries") or []
        rg = rep_p.get("group_summaries") or []
        if len(og) != len(rg):
            issues.append(f"Panel {pid} group count drift")
        else:
            for g1, g2 in zip(og, rg):
                if g1.get("mean") is not None and g2.get("mean") is not None:
                    if abs(float(g1["mean"]) - float(g2["mean"])) > tol:
                        issues.append(f"Panel {pid} group '{g1.get('group')}' mean drift in replay")
    elif ptype == "standardized_zscore_profile":
        if orig_p.get("features") != rep_p.get("features"):
            issues.append(f"Panel {pid} Z-profile feature order drift in replay")
    elif ptype == "bivariate_ols_scatter":
        if abs(float(orig_p["statistical_tests"]["pearson_r"]) - float(rep_p["statistical_tests"]["pearson_r"])) > tol:
            issues.append(f"Panel {pid} Pearson r drift in replay")
        if orig_p.get("ols_slope") is not None and rep_p.get("ols_slope") is not None:
            if abs(float(orig_p["ols_slope"]) - float(rep_p["ols_slope"])) > tol:
                issues.append(f"Panel {pid} OLS slope drift in replay")
    elif ptype in ("cross_sectional_stratum_points", "ordered_progression_ribbon", "target_distribution_diagnostic"):
        om = (orig_p.get("y_summary") or {}).get("mean")
        rm = (rep_p.get("y_summary") or {}).get("mean")
        if om is not None and rm is not None and abs(float(om) - float(rm)) > tol:
            issues.append(f"Panel {pid} y_summary.mean drift in replay")
    elif ptype == "normal_qq_diagnostic":
        if orig_p.get("qq_available") != rep_p.get("qq_available"):
            issues.append(f"Panel {pid} qq_available drift in replay")
        if orig_p.get("qq_r") is not None and rep_p.get("qq_r") is not None:
            if abs(float(orig_p["qq_r"]) - float(rep_p["qq_r"])) > tol:
                issues.append(f"Panel {pid} qq_r drift in replay")
    elif ptype == "correlation_heatmap":
        m1 = np.asarray(orig_p.get("corr_matrix", []), dtype=float)
        m2 = np.asarray(rep_p.get("corr_matrix", []), dtype=float)
        if m1.shape != m2.shape or not np.allclose(m1,m2,equal_nan=True,rtol=0,atol=tol):
            issues.append(f"Panel {pid} correlation matrix drift in replay")
        for key in ("p_holm_matrix","holm_family_size","excluded_incomplete_n","unavailable_columns"):
            if orig_p.get(key)!=rep_p.get(key):
                issues.append(f"Panel {pid} replay mismatch for {key}")
    return issues


def audit_reproduce_script(
    repro_path: Path,
    data_path: Path,
    orig_manifest: dict[str, Any],
    run_subprocess: bool = True,
) -> dict[str, Any]:
    """Gate 7: Verify zero skill imports, isolated cwd/PYTHONPATH execution, timing, SHA-256, and replay vector/raster parity."""
    if not repro_path.is_file():
        return {"passed": False, "error": f"Missing reproduce script: {repro_path}"}
    src = repro_path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(src)
    except SyntaxError as exc:
        return {"passed": False, "error": f"SyntaxError in reproduce script: {exc}"}

    bad_imports: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".")[0]
                if root_mod in FORBIDDEN_SKILL_IMPORTS:
                    bad_imports.append(root_mod)
        elif isinstance(node, ast.ImportFrom) and node.module:
            root_mod = node.module.split(".")[0]
            if root_mod in FORBIDDEN_SKILL_IMPORTS:
                bad_imports.append(root_mod)

    if bad_imports:
        return {"passed": False, "error": f"Reproduce script imports skill modules: {bad_imports}"}

    if not run_subprocess:
        return {"passed": True, "standalone_ast_verified": True, "subprocess_executed": False, "replay_elapsed_seconds": 0.0}

    # Copy script to an isolated temp directory and run with `cwd=tmpd` and `PYTHONPATH=""` so skill dir is completely unreachable!
    with tempfile.TemporaryDirectory(prefix="repro_verify_") as tmpd:
        tmp_path = Path(tmpd)
        isolated_script = tmp_path / repro_path.name
        isolated_script.write_text(src, encoding="utf-8")
        env = dict(os.environ)
        env["PYTHONPATH"] = ""
        t_rep0 = time.perf_counter()
        try:
            proc = subprocess.run(
                [sys.executable, "-I" if False else "-B", str(isolated_script), "--data", str(data_path.resolve()), "--out-dir", str(tmp_path)],
                cwd=str(tmp_path),
                capture_output=True,
                text=True,
                timeout=60,
                env=env,
            )
        except subprocess.TimeoutExpired:
            return {"passed": False, "error": "Standalone reproduce script timed out after 60s"}
        replay_secs = round(time.perf_counter() - t_rep0, 3)

        rep_man_path = tmp_path / "reproduced_manifest.json"
        rep_png = tmp_path / "reproduced_figure.png"
        rep_pdf = tmp_path / "reproduced_figure.pdf"
        rep_svg = tmp_path / "reproduced_figure.svg"
        if proc.returncode != 0 or not (rep_man_path.is_file() and rep_png.is_file() and rep_pdf.is_file() and rep_svg.is_file()):
            return {
                "passed": False,
                "returncode": proc.returncode,
                "replay_elapsed_seconds": replay_secs,
                "stderr_tail": proc.stderr[-400:] if proc.stderr else "",
            }

        rep_man = json.loads(rep_man_path.read_text(encoding="utf-8"))
        parity_issues: list[str] = []

        if rep_man.get("verified_source_sha256") != orig_manifest["source_provenance"].get("source_sha256"):
            parity_issues.append("Reproduced source SHA-256 digest does not match original provenance")
        if rep_man.get("figure_title") != orig_manifest.get("figure_title"):
            parity_issues.append(f"Figure title drift: '{rep_man.get('figure_title')}' != '{orig_manifest.get('figure_title')}'")
        if rep_man.get("recommended_chart") != orig_manifest.get("recommended_chart"):
            parity_issues.append(
                f"Chart type drift: {rep_man.get('recommended_chart')} != {orig_manifest.get('recommended_chart')}"
            )
        orig_panels = orig_manifest.get("panels", [])
        rep_panels = rep_man.get("panels", [])
        if len(rep_panels) != len(orig_panels):
            parity_issues.append(f"Panel count drift: reproduced={len(rep_panels)} != original={len(orig_panels)}")
        else:
            for op, rp in zip(orig_panels, rep_panels):
                if op.get("panel_type") != rp.get("panel_type"):
                    parity_issues.append(f"Panel {op.get('panel_id')} type drift: {rp.get('panel_type')} != {op.get('panel_type')}")
                if int(op.get("n_analyzed", 0)) != int(rp.get("n_analyzed", -1)):
                    parity_issues.append(f"Panel {op.get('panel_id')} n_analyzed drift: {rp.get('n_analyzed')} != {op.get('n_analyzed')}")
                parity_issues.extend(_compare_panel_numeric_parity(op, rp))

        target_mm = float(orig_manifest["target_width_mm"])
        rep_vec = audit_vector_exports(rep_pdf, rep_svg, target_width_mm=target_mm)
        rep_ras = audit_raster_canvas(rep_png, target_width_mm=target_mm, min_dpi=300)
        if not rep_vec["passed"]:
            parity_issues.append(f"Reproduced vector check failed: {rep_vec['issues']}")
        if not rep_ras["passed"]:
            parity_issues.append("Reproduced raster DPI/width/margin check failed")

        orig_png = Path(orig_manifest["exported_files"]["png"])
        if orig_png.is_file():
            with Image.open(orig_png) as im_o, Image.open(rep_png) as im_r:
                if abs(im_o.size[0] - im_r.size[0]) > 2 or abs(im_o.size[1] - im_r.size[1]) > 2:
                    parity_issues.append(f"Reproduced PNG pixel size {im_r.size} differs from original {im_o.size}")
                elif im_o.size == im_r.size:
                    arr_o = np.asarray(im_o.convert("RGB"), dtype=np.float32)
                    arr_r = np.asarray(im_r.convert("RGB"), dtype=np.float32)
                    mad_px = float(np.mean(np.abs(arr_o - arr_r)))
                    if mad_px > 2.5:
                        parity_issues.append(f"Reproduced PNG raster mean pixel difference {mad_px:.2f} > 2.5 tolerance")

        return {
            "passed": len(parity_issues) == 0,
            "standalone_ast_verified": True,
            "subprocess_executed": True,
            "isolated_working_dir_verified": True,
            "replay_elapsed_seconds": replay_secs,
            "sha256_verified_on_replay": rep_man.get("verified_source_sha256") == orig_manifest["source_provenance"].get("source_sha256"),
            "reproduced_panel_count": len(rep_panels),
            "parity_issues": parity_issues,
        }


def run_full_figure_audit(
    manifest_path: Path,
    data_override: Path | None = None,
    verify_reproduce: bool = True,
    plan_required_features: list[str] | None = None,
) -> dict[str, Any]:
    """Run all 7 post-render verification gates across vector, raster, layout, accessibility, mark-fidelity, caption, and replay."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = manifest["exported_files"]
    src_path = data_override or Path(manifest["source_provenance"]["source_path"])
    target_mm = float(manifest["target_width_mm"])
    svg_path = Path(files["svg"])
    svg_scene = _parse_svg_scene_index(svg_path)

    vec_res = audit_vector_exports(Path(files["pdf"]), svg_path, target_width_mm=target_mm)
    ras_res = audit_raster_canvas(Path(files["png"]), target_mm, min_dpi=300)
    lay_res = audit_typography_and_layout(manifest, svg_scene)
    col_res = audit_color_accessibility(
        manifest.get("palette_colors_used", []),
        panels=manifest.get("panels", []),
        svg_scene=svg_scene,
        plotted_label_lookup=manifest.get("plotted_label_lookup", {}),
    )
    fid_res = reconcile_data_fidelity(
        manifest, data_override=src_path, svg_scene=svg_scene, plan_required_features=plan_required_features
    )
    cap_res = audit_caption_completeness(Path(files["caption_markdown"]), manifest)
    rep_res = audit_reproduce_script(
        Path(files["reproduce_script"]), src_path, orig_manifest=manifest, run_subprocess=verify_reproduce
    )

    actual_min_pt = float(manifest.get("actual_min_rendered_fontsize_pt", 0.0))
    font_ok = actual_min_pt >= 7.0 and lay_res["passed"]

    gates = {
        "vector_and_font_embedding": vec_res,
        "raster_dpi_and_margins": ras_res,
        "typography_and_layout_integrity": lay_res,
        "colorblind_and_grayscale_contrast": col_res,
        "source_data_to_figure_fidelity": fid_res,
        "self_contained_caption": cap_res,
        "standalone_reproducibility": rep_res,
    }
    all_passed = all(g["passed"] for g in gates.values())
    failed_gates = [name for name, g in gates.items() if not g["passed"]]

    return sanitize_for_strict_json({
        "audit_version": "5.0",
        "gate_count": len(gates),
        "passed": all_passed,
        "failed_gates": failed_gates,
        "actual_min_rendered_fontsize_pt": actual_min_pt,
        "min_font_floor_pt_ok": actual_min_pt >= 7.0,
        "gates": gates,
    })


def main() -> int:
    ap = argparse.ArgumentParser(description="Run 7-gate scientific figure, SVG mark-fidelity & layout audit v5")
    ap.add_argument("--manifest", type=Path, required=True, help="Path to plot_manifest.json or <stem>_manifest.json")
    ap.add_argument("--data", type=Path, default=None, help="Optional override path to source SQLite/CSV")
    ap.add_argument("--skip-reproduce-exec", action="store_true", help="Only AST-check reproduce script")
    ap.add_argument("--out", type=Path, default=None, help="Output JSON report path")
    args = ap.parse_args()

    result = run_full_figure_audit(
        args.manifest,
        data_override=args.data,
        verify_reproduce=not args.skip_reproduce_exec,
    )
    if args.out:
        atomic_write_json(args.out, result)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
