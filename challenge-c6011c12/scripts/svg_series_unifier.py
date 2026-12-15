#!/usr/bin/env python3
"""Editable SVG Series Unifier, Hybrid Verified Image-Edit Composer, Stage Synthesizer & Gated PNG Renderer (v3).

Upgrades over v2:
1. Consumes approved `image_gen_orchestrator` outputs (`role_master_artwork` in `<defs>/<symbol>` and
   `panel_edit_candidate` in hybrid SVG artwork layers or `pure_png` deliverables) directly into the
   scored outputs while keeping protected scientific regions, canonical slot icons, and text-free
   editable SVG label overlays under 100% deterministic control.
2. Preserves source CSS cascade without exposing stale presentation attributes, protects internal plot
   traces (`edge_baseline`, Raman/XRD curves), embedded `<image>` micrographs, bare scientific circles,
   and unrelated `<use>` symbols, and reconciles assets strictly by `(figure_id, node_id, object_type,
   asset_id, slot_id)` honoring per-node explicit counts (`3/1` stays `3/1`) and `0`-count prohibitions.
3. Fixes `unify_raster_panel_svg`: does not fabricate `node_count = 1`, does not dump tray icons as
   scientific instances, and lays out captions with non-overlapping measured line spacing.
4. Publication aesthetics: `.sci-annotation-label` distinct from `.sci-edge-label`, signed relative `<tspan>`
   units (`70%`, `-0.35em`), TrueType glyph-measured card widths (no 340px clip cap), multi-row bounded
   icon grids, and obstacle-aware connector routing (self-loops, reciprocal lanes, skipped-node arches).
5. Capable-backend-first `render_svg_to_png` with per-backend compatibility gating (`preserveAspectRatio`
   viewport matrix, cycle detection, in-parent paint-order markers), meaningful region coverage checks,
   per-attempt temp cleanup, staged atomic publication, and `contact_sheet.png` generation.
"""
from __future__ import annotations

import argparse
import base64
import copy
import io
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from contract_guard import atomic_write_json, load_resources_manifest
from image_gen_orchestrator import compile_validated_image_jobs, execute_and_verify_image_jobs
from style_and_asset_extractor import (
    _EXPLICIT_CONNECTOR_TOKEN_RE,
    _PLOT_TRACE_HINT_RE,
    compile_image_gen_plan,
    load_full_asset_catalog_for_plan,
    resolve_asset_for_object,
)
from svg_geometry_and_css import (
    IDENTITY_AFFINE,
    INHERITABLE_SVG_PROPS,
    NON_RENDERED_CONTAINERS,
    PRESENTATION_SVG_PROPS,
    SHAPE_TAGS,
    SVG_NS,
    XLINK_NS,
    Affine2D,
    affine_to_svg_transform,
    apply_mat,
    compute_cascaded_styles,
    compute_viewport_matrix,
    compute_world_geometry,
    connector_endpoints_and_tangents_world,
    element_local_bbox,
    hex_to_rgb,
    infer_layout_orientation_from_nodes,
    invert_affine,
    is_element_effectively_hidden,
    lighten_hex,
    load_measurement_font,
    local_tag,
    mat_mul,
    measure_text_px,
    namespace_svg_fragment_ids,
    normalize_hex_color,
    parse_inline_style,
    parse_number_list,
    parse_numeric_px,
    parse_transform_matrix,
    parse_viewbox,
    sample_path_points,
    slugify_id,
)

ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)


# Backward-compatible exports used by auditor / tests
def compute_world_bboxes(root: ET.Element) -> tuple[dict[ET.Element, tuple[float, float, float, float]], dict[ET.Element, ET.Element]]:
    bbs, _, pars = compute_world_geometry(root)
    return bbs, pars


def compute_world_transforms(root: ET.Element) -> dict[ET.Element, Affine2D]:
    _, mats, _ = compute_world_geometry(root)
    return mats


def infer_layout_orientation(centers: list[tuple[float, float]], default_ori: str = "horizontal") -> str:
    return infer_layout_orientation_from_nodes(centers, default_ori=default_ori)


def collect_svg_texts(root: ET.Element) -> list[str]:
    cascaded, parent_map = compute_cascaded_styles(root)
    out: list[str] = []

    def _walk(node: ET.Element) -> None:
        if is_element_effectively_hidden(node, cascaded, parent_map):
            return
        if local_tag(node) == "text":
            raw = "".join(node.itertext()).strip()
            norm = re.sub(r"\s+", " ", raw)
            if norm:
                out.append(norm)
            return
        for ch in list(node):
            _walk(ch)

    _walk(root)
    return out


def _build_unified_defs_element(
    style_cfg: dict[str, Any],
    asset_catalog: dict[str, dict[str, Any]],
    needed_asset_ids: set[str],
) -> ET.Element:
    defs = ET.Element(f"{{{SVG_NS}}}defs")
    conn_cfg = style_cfg["connectors"]
    conn_color = conn_cfg["stroke_color"]
    msz = max(4.0, float(conn_cfg.get("marker_size", 7.0)))
    typo = style_cfg["typography"]

    m_end = ET.SubElement(
        defs,
        f"{{{SVG_NS}}}marker",
        {
            "id": "sci-arrow-end",
            "viewBox": "0 0 10 10",
            "refX": "8.5",
            "refY": "5",
            "markerWidth": f"{msz:g}",
            "markerHeight": f"{msz:g}",
            "orient": "auto",
        },
    )
    ET.SubElement(m_end, f"{{{SVG_NS}}}path", {"d": "M 0.5 1.2 L 9.5 5 L 0.5 8.8 z", "fill": conn_color})

    m_start = ET.SubElement(
        defs,
        f"{{{SVG_NS}}}marker",
        {
            "id": "sci-arrow-start",
            "viewBox": "0 0 10 10",
            "refX": "1.5",
            "refY": "5",
            "markerWidth": f"{msz:g}",
            "markerHeight": f"{msz:g}",
            "orient": "auto",
        },
    )
    ET.SubElement(m_start, f"{{{SVG_NS}}}path", {"d": "M 9.5 1.2 L 0.5 5 L 9.5 8.8 z", "fill": conn_color})

    # Distinct `.sci-edge-label` vs `.sci-annotation-label` so CSS NEVER overrides annotation font sizes or plot colors!
    style_el = ET.SubElement(defs, f"{{{SVG_NS}}}style", {"id": "sci-unified-theme"})
    style_el.text = (
        f"\ntext, tspan {{ font-family: {typo['font_family']}; }}\n"
        f".sci-figure-title {{ font-size: {typo['title_size']}px; font-weight: {typo['title_weight']}; fill: {typo['text_color']}; }}\n"
        f".sci-node-label {{ font-size: {typo['node_label_size']}px; font-weight: {typo['label_weight']}; fill: {typo['text_color']}; }}\n"
        f".sci-node-sublabel {{ font-size: {typo['sublabel_size']}px; font-weight: {typo['body_weight']}; fill: {style_cfg['palette'].get('text_secondary', '#475569')}; }}\n"
        f".sci-edge-label {{ font-size: {typo['edge_label_size']}px; font-weight: {typo['body_weight']}; fill: {typo['text_color']}; }}\n"
        f".sci-annotation-label {{ font-weight: {typo['body_weight']}; }}\n"
    )

    for aid in sorted(needed_asset_ids):
        entry = asset_catalog.get(aid)
        if not entry or not entry.get("svg_symbol_xml"):
            continue
        raw_sym = entry["svg_symbol_xml"]
        try:
            sym_el = ET.fromstring(raw_sym)
            defs.append(sym_el)
        except ET.ParseError:
            wrapped = f'<svg xmlns="{SVG_NS}" xmlns:xlink="{XLINK_NS}">{raw_sym}</svg>'
            sym_wrapper = ET.fromstring(wrapped)
            for ch in list(sym_wrapper):
                defs.append(ch)
    return defs


def _preserve_cascaded_styles_on_tree(root: ET.Element, cascaded: dict[ET.Element, dict[str, str]]) -> None:
    """Materialize cascaded CSS properties onto elements (OVERWRITING stale presentation attributes that were
    overridden by CSS rules!) before replacing `<style>`, so untouched scientific plot curves, clipPaths, and
    nested selectors never lose their true cascaded appearance.
    """
    keep_props = (
        "fill",
        "stroke",
        "stroke-width",
        "stroke-dasharray",
        "stroke-linecap",
        "stroke-linejoin",
        "opacity",
        "fill-opacity",
        "stroke-opacity",
        "display",
        "visibility",
        "clip-path",
        "filter",
        "mask",
        "marker-end",
        "marker-start",
        "font-family",
        "font-size",
        "font-weight",
        "text-anchor",
        "baseline-shift",
    )
    for elem in root.iter():
        if elem is root or local_tag(elem) in {"style", "defs", "symbol", "marker", "clipPath", "mask", "pattern"}:
            continue
        eff = cascaded.get(elem, {})
        in_props = parse_inline_style(elem.get("style"))
        # Only materialize properties explicitly declared on element, inline style, or matched CSS rules
        for p in keep_props:
            if p in eff and (elem.get(p) is not None or p in in_props or elem.get("class") or elem.get("id")):
                elem.set(p, eff[p])


def _clean_conflicting_style_attrs(elem: ET.Element, drop_props: set[str]) -> None:
    if "style" in elem.attrib:
        st = parse_inline_style(elem.get("style"))
        for p in drop_props:
            st.pop(p, None)
        if st:
            elem.set("style", "; ".join(f"{k}: {v}" for k, v in st.items()))
        else:
            del elem.attrib["style"]


def _lookup_role_style(primary_role: str, style_cfg: dict[str, Any], fallback_hint: str = "") -> dict[str, str]:
    roles = style_cfg.get("semantic_roles", {})
    pr = (primary_role or "").strip()
    if pr in roles:
        return roles[pr]
    prl = pr.lower()
    for rk, rv in roles.items():
        if rk.lower() == prl:
            return rv
    probe = f"{pr} {fallback_hint}".strip().lower()
    for rk, rv in roles.items():
        if rk == "default":
            continue
        if (len(rk) >= 3 and rk.lower() in probe) or (len(prl) >= 3 and prl in rk.lower()):
            return rv
    return roles.get("default") or {
        "stroke": style_cfg["palette"]["primary"],
        "fill": lighten_hex(style_cfg["palette"]["primary"], 0.87),
        "text_color": style_cfg["typography"]["text_color"],
        "badge_color": style_cfg["palette"]["primary"],
    }


def _create_use_element(
    symbol_id: str,
    asset_id: str,
    object_type: str,
    node_id: str,
    slot_id: str,
    x: float,
    y: float,
    w: float,
    h: float,
    transform_str: str = "",
) -> ET.Element:
    attrs = {
        "class": "sci-asset-instance",
        "data-asset-id": asset_id,
        "data-object-type": object_type,
        "data-node-id": node_id,
        "data-slot-id": slot_id,
        "href": f"#{symbol_id}",
        f"{{{XLINK_NS}}}href": f"#{symbol_id}",
        "x": f"{x:.2f}",
        "y": f"{y:.2f}",
        "width": f"{w:.2f}",
        "height": f"{h:.2f}",
    }
    if transform_str:
        attrs["transform"] = transform_str
    return ET.Element(f"{{{SVG_NS}}}use", attrs)


def _point_near_bbox(pt: tuple[float, float], bb: tuple[float, float, float, float], tol: float = 22.0) -> bool:
    return (bb[0] - tol <= pt[0] <= bb[2] + tol) and (bb[1] - tol <= pt[1] <= bb[3] + tol)


def _compute_multi_row_icon_grid(
    cnt: int,
    box_x: float,
    box_y: float,
    box_w: float,
    avail_h: float,
    max_icon_sz: float,
    has_text_below: bool = True,
) -> tuple[float, list[tuple[float, float]]]:
    """Compute bounded multi-row `(x, y)` icon slots inside `(box_x, box_y, box_w, avail_h)` with legible size."""
    if cnt <= 0:
        return 0.0, []
    max_cols = min(cnt, max(1, min(5, int((box_w - 12.0) // 22.0))))
    rows = math.ceil(cnt / max_cols)
    cols = math.ceil(cnt / rows)
    gap_x = 5.0 if cols <= 4 else 3.5
    gap_y = 4.0
    fit_w = (box_w - 14.0 - max(0, cols - 1) * gap_x) / max(1, cols)
    fit_h = (avail_h - max(0, rows - 1) * gap_y) / max(1, rows)
    isz = max(10.0, min(max_icon_sz, fit_w, fit_h))

    tot_grid_h = rows * isz + max(0, rows - 1) * gap_y
    start_y = box_y + (6.0 if has_text_below else max(4.0, (avail_h - tot_grid_h) * 0.5))
    coords: list[tuple[float, float]] = []
    idx = 0
    for r in range(rows):
        row_cnt = min(cols, cnt - idx)
        row_w = row_cnt * isz + max(0, row_cnt - 1) * gap_x
        sx = box_x + max(4.0, (box_w - row_w) * 0.5)
        sy = start_y + r * (isz + gap_y)
        for c in range(row_cnt):
            coords.append((sx + c * (isz + gap_x), sy))
            idx += 1
    return isz, coords


# ---------------------------------------------------------------------------
# 1. Non-Destructive Existing SVG Unification (`unify_existing_svg`)
# ---------------------------------------------------------------------------


def unify_existing_svg(
    source_svg_path: Path,
    fig_plan: dict[str, Any],
    style_cfg: dict[str, Any],
    asset_catalog: dict[str, dict[str, Any]],
    global_rules: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    tree = ET.parse(source_svg_path)
    root = tree.getroot()
    cascaded, parent_map = compute_cascaded_styles(root)
    bboxes, world_mats, _ = compute_world_geometry(root, cascaded)

    vb_x, vb_y, canvas_w, canvas_h = parse_viewbox(
        root.get("viewBox"),
        parse_numeric_px(root.get("width"), 800.0),
        parse_numeric_px(root.get("height"), 400.0),
    )
    if not root.get("viewBox"):
        root.set("viewBox", f"0 0 {canvas_w:g} {canvas_h:g}")
    if not root.get("width"):
        root.set("width", f"{canvas_w:g}")
    if not root.get("height"):
        root.set("height", f"{canvas_h:g}")

    original_labels = collect_svg_texts(root)

    # Materialize cascaded styles onto untouched elements BEFORE removing `<style>`
    _preserve_cascaded_styles_on_tree(root, cascaded)

    preserved_defs_children: list[ET.Element] = []
    reserved_def_ids = {"sci-arrow-end", "sci-arrow-start", "sci-unified-theme"} | {
        e["symbol_id"] for e in asset_catalog.values() if isinstance(e, dict) and e.get("symbol_id")
    }
    defs_descendants: set[ET.Element] = set()
    for ch in list(root):
        ctag = local_tag(ch)
        if ctag == "style":
            root.remove(ch)
        elif ctag == "defs":
            for sub in ch.iter():
                defs_descendants.add(sub)
            for dch in list(ch):
                if local_tag(dch) != "style" and (dch.get("id") not in reserved_def_ids):
                    preserved_defs_children.append(copy.deepcopy(dch))
            root.remove(ch)

    canvas_area = max(1.0, canvas_w * canvas_h)
    bg_rects: list[ET.Element] = []
    stage_rects: list[ET.Element] = []
    primary_shapes: list[ET.Element] = []
    tiny_poly_candidates: list[ET.Element] = []
    line_like_candidates: list[ET.Element] = []
    text_elems: list[ET.Element] = []
    protected_elements: set[ET.Element] = set()

    for elem in list(root.iter()):
        if elem is root or elem in defs_descendants or is_element_effectively_hidden(elem, cascaded, parent_map):
            continue
        tag = local_tag(elem)
        if tag in NON_RENDERED_CONTAINERS or tag == "tspan":
            continue
        bb = bboxes.get(elem)
        eff = cascaded.get(elem, {})
        if tag == "text":
            text_elems.append(elem)
            continue
        if tag in {"image", "use"}:
            # Never promote `<image>` micrographs or existing `<use>` symbols into primary card shapes!
            if tag == "image":
                protected_elements.add(elem)
            continue

        eid = elem.get("id") or ""
        cls = elem.get("class") or ""
        hint = f"{eid} {cls} {elem.get('data-role') or ''} {elem.get('data-object-type') or ''}".strip()

        # Protect internal plot curves, spectra, axes, baselines (e.g. `edge_baseline`, `raman_trace`)!
        if _PLOT_TRACE_HINT_RE.search(hint):
            protected_elements.add(elem)
            continue

        me_val = (eff.get("marker-end") or elem.get("marker-end") or "").strip().lower()
        ms_val = (eff.get("marker-start") or elem.get("marker-start") or "").strip().lower()
        has_real_marker = (bool(me_val) and me_val != "none") or (bool(ms_val) and ms_val != "none")
        explicit_conn_hint = bool(_EXPLICIT_CONNECTOR_TOKEN_RE.search(hint)) or has_real_marker

        if tag in {"polygon", "path"} and bb is not None:
            bw, bh = bb[2] - bb[0], bb[3] - bb[1]
            if bw <= 18.0 and bh <= 18.0 and (bw * bh) <= 260.0:
                tiny_poly_candidates.append(elem)
                continue

        if tag in {"line", "polyline"} or explicit_conn_hint:
            line_like_candidates.append(elem)
            continue

        if tag == "path":
            _, is_closed = sample_path_points(elem.get("d") or "")
            fill_raw = (eff.get("fill") or elem.get("fill") or "").strip().lower()
            if not is_closed and (fill_raw in {"", "none", "transparent"} or normalize_hex_color(fill_raw) is None):
                line_like_candidates.append(elem)
                continue

        if tag in SHAPE_TAGS and bb is not None:
            bw, bh = bb[2] - bb[0], bb[3] - bb[1]
            area_ratio = (bw * bh) / canvas_area
            if tag == "rect" and (area_ratio >= 0.85 or hint.lower() in {"bg", "background", "canvas", "sci-canvas-bg"}):
                bg_rects.append(elem)
            elif tag == "rect" and 0.24 <= area_ratio < 0.85 and (
                any(w in hint.lower() for w in ("stage", "panel", "group", "frame", "container")) or area_ratio >= 0.35
            ):
                stage_rects.append(elem)
            elif tag in {"circle", "ellipse"} and bw < 48.0 and bh < 48.0 and not (elem.get("data-node-id") or elem.get("data-object-type")):
                par_g = parent_map.get(elem)
                if par_g is None or not (par_g.get("data-node-id") or par_g.get("data-object-type") or "sci-node" in (par_g.get("class") or "")):
                    protected_elements.add(elem)
                else:
                    primary_shapes.append(elem)
            elif bw >= 20.0 and bh >= 20.0:
                primary_shapes.append(elem)

    # Pass 2: Build semantic nodes
    semantic_nodes: list[dict[str, Any]] = []
    used_shapes: set[ET.Element] = set()
    for sh in sorted(primary_shapes, key=lambda e: (bboxes[e][2] - bboxes[e][0]) * (bboxes[e][3] - bboxes[e][1]), reverse=True):
        if sh in used_shapes:
            continue
        sbb = bboxes[sh]
        contained = False
        for prev in semantic_nodes:
            pbb = prev["bbox"]
            if sbb[0] >= pbb[0] - 3.0 and sbb[1] >= pbb[1] - 3.0 and sbb[2] <= pbb[2] + 3.0 and sbb[3] <= pbb[3] + 3.0:
                prev["sub_shapes"].append(sh)
                used_shapes.add(sh)
                contained = True
                break
        if contained:
            continue
        used_shapes.add(sh)
        parent_g = parent_map.get(sh)
        node_group = parent_g if (parent_g is not None and parent_g is not root and local_tag(parent_g) == "g") else None
        if node_group is not None:
            gbb = bboxes.get(node_group, sbb)
            if (gbb[2] - gbb[0]) > (sbb[2] - sbb[0]) * 2.4 or (gbb[3] - gbb[1]) > (sbb[3] - sbb[1]) * 2.4:
                node_group = None

        assoc_texts: list[ET.Element] = []
        for te in text_elems:
            if node_group is not None and parent_map.get(te) is node_group:
                assoc_texts.append(te)
                continue
            tbb = bboxes.get(te)
            if tbb is not None:
                tcx, tcy = 0.5 * (tbb[0] + tbb[2]), 0.5 * (tbb[1] + tbb[3])
                if (sbb[0] - 18.0 <= tcx <= sbb[2] + 18.0) and (sbb[1] - 14.0 <= tcy <= sbb[3] + 30.0):
                    assoc_texts.append(te)

        lbl_str = " ".join("".join(t.itertext()).strip() for t in assoc_texts if "".join(t.itertext()).strip()).strip()
        nid = (
            (node_group.get("data-node-id") or node_group.get("id") if node_group is not None else None)
            or sh.get("data-node-id")
            or sh.get("id")
            or f"node_{len(semantic_nodes) + 1:02d}"
        )
        explicit_otype = (
            (node_group.get("data-object-type") or node_group.get("data-role") if node_group is not None else None)
            or sh.get("data-object-type")
            or sh.get("data-role")
            or ""
        ).strip()
        hint_tokens = " ".join(
            filter(
                None,
                [
                    nid,
                    explicit_otype,
                    sh.get("class"),
                    node_group.get("class") if node_group is not None else None,
                    lbl_str,
                ],
            )
        )
        # Collect ONLY confirmed prior managed `sci-asset-instance` `<use>` elements (leave unrelated scientific `<use>` untouched!)
        managed_uses: list[ET.Element] = []
        scan_host = node_group if node_group is not None else sh
        for sub_el in scan_host.iter():
            if local_tag(sub_el) == "use":
                u_cls = set((sub_el.get("class") or "").split())
                u_href = (sub_el.get("href") or sub_el.get(f"{{{XLINK_NS}}}href") or sub_el.get("xlink:href") or "").lstrip("#")
                if "sci-asset-instance" in u_cls or sub_el.get("data-asset-id") or u_href.startswith("asset-"):
                    managed_uses.append(sub_el)

        semantic_nodes.append(
            {
                "node_id": str(nid),
                "explicit_object_type": explicit_otype,
                "shape": sh,
                "group": node_group,
                "sub_shapes": [],
                "managed_uses": managed_uses,
                "texts": assoc_texts,
                "label": lbl_str,
                "hint": hint_tokens,
                "bbox": sbb,
                "center": (0.5 * (sbb[0] + sbb[2]), 0.5 * (sbb[1] + sbb[3])),
            }
        )

    # Pass 3: Confirm flowchart connectors & match arrowheads by endpoint + tangent + polygon tip geometry
    node_groups_set = {nd["group"] for nd in semantic_nodes if nd["group"] is not None}
    connectors: list[tuple[ET.Element, tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]] | None]] = []

    def _inside_node_group(el: ET.Element) -> bool:
        cur = parent_map.get(el)
        while cur is not None and cur is not root:
            if cur in node_groups_set:
                return True
            cur = parent_map.get(cur)
        return False

    for cand in line_like_candidates:
        if _inside_node_group(cand) or cand in protected_elements:
            protected_elements.add(cand)
            continue
        eff = cascaded.get(cand, {})
        hint = f"{cand.get('id') or ''} {cand.get('class') or ''} {cand.get('data-role') or ''}"
        me_v = (eff.get("marker-end") or cand.get("marker-end") or "").strip().lower()
        ms_v = (eff.get("marker-start") or cand.get("marker-start") or "").strip().lower()
        has_real_marker = (bool(me_v) and me_v != "none") or (bool(ms_v) and ms_v != "none")
        explicit_conn = bool(_EXPLICIT_CONNECTOR_TOKEN_RE.search(hint)) or has_real_marker
        ep_info = connector_endpoints_and_tangents_world(cand, world_mats.get(cand, IDENTITY_AFFINE))
        bridges_two_nodes = False
        if ep_info is not None and len(semantic_nodes) >= 2:
            p1, p2, _, _ = ep_info
            n1 = {i for i, n in enumerate(semantic_nodes) if _point_near_bbox(p1, n["bbox"], tol=24.0)}
            n2 = {i for i, n in enumerate(semantic_nodes) if _point_near_bbox(p2, n["bbox"], tol=24.0)}
            bridges_two_nodes = bool(n1 and n2 and n1 != n2)
        if explicit_conn or bridges_two_nodes:
            connectors.append((cand, ep_info))
        else:
            protected_elements.add(cand)

    # Match legacy polygon arrowheads by endpoint proximity AND tangent alignment!
    arrowheads: list[ET.Element] = []
    end_matched_connectors: set[ET.Element] = set()
    start_matched_connectors: set[ET.Element] = set()
    for tp in tiny_poly_candidates:
        if _inside_node_group(tp):
            continue
        tbb = bboxes.get(tp)
        if tbb is None:
            continue
        tcx, tcy = 0.5 * (tbb[0] + tbb[2]), 0.5 * (tbb[1] + tbb[3])
        # Compute polygon tip vector (vertex furthest from base centroid) if polygon
        p_nums = parse_number_list(tp.get("points"))
        tip_matched = False
        wmat_tp = world_mats.get(tp, IDENTITY_AFFINE)
        w_verts = [apply_mat(wmat_tp, p_nums[k], p_nums[k + 1]) for k in range(0, len(p_nums) - 1, 2)] if len(p_nums) >= 6 else []

        for c_el, ep_info in connectors:
            if ep_info is None:
                continue
            p1, p2, s_dir, e_dir = ep_info
            if math.hypot(tcx - p2[0], tcy - p2[1]) <= 16.0:
                if not w_verts or max((v[0] - tcx) * e_dir[0] + (v[1] - tcy) * e_dir[1] for v in w_verts) >= 0.5:
                    end_matched_connectors.add(c_el)
                    tip_matched = True
            elif math.hypot(tcx - p1[0], tcy - p1[1]) <= 16.0:
                if not w_verts or max((v[0] - tcx) * (-s_dir[0]) + (v[1] - tcy) * (-s_dir[1]) for v in w_verts) >= 0.5:
                    start_matched_connectors.add(c_el)
                    tip_matched = True
        hint_tp = f"{tp.get('id') or ''} {tp.get('class') or ''}".lower()
        if tip_matched or any(w in hint_tp for w in ("arrowhead", "arrow-head", "arrow_tip")):
            arrowheads.append(tp)

    detected_ori = fig_plan.get("layout_orientation") or infer_layout_orientation_from_nodes(
        [n["center"] for n in semantic_nodes],
        default_ori=style_cfg["layout_rules"]["default_orientation"],
    )
    if detected_ori == "vertical":
        semantic_nodes.sort(key=lambda n: (round(n["center"][1] / 20.0), n["center"][0]))
    else:
        semantic_nodes.sort(key=lambda n: (round(n["center"][0] / 20.0), n["center"][1]))

    # Resolve per-node object_type & build strict `(figure_id, node_id, object_type, asset_id, slot_id)` placement ledger!
    req_assets: list[dict[str, Any]] = copy.deepcopy(fig_plan.get("required_assets") or [])
    stage_bindings = fig_plan.get("stage_object_bindings") or {}
    local_repl = dict(global_rules or {})
    local_repl.update(fig_plan.get("object_Replacements") or {})

    for nd in semantic_nodes:
        matched_otype = nd["explicit_object_type"]
        matched_aid: str | None = None
        hl = nd["hint"].lower()
        for pat, target_aid in local_repl.items():
            if str(pat).lower() in hl:
                matched_aid = resolve_asset_for_object(str(pat), str(target_aid), asset_catalog, stage_bindings=stage_bindings, strict_explicit=True)
                matched_otype = matched_otype or str(pat)
                break
        if not matched_aid and matched_otype:
            matched_aid = resolve_asset_for_object(matched_otype, None, asset_catalog, stage_bindings=stage_bindings)
        if not matched_aid:
            for ra in req_assets:
                ot = str(ra.get("object_type") or "").lower()
                aid = str(ra.get("asset_id") or "")
                aliases = [str(a).lower() for a in asset_catalog.get(aid, {}).get("aliases", [])] + [ot, aid.lower()]
                if any(a and len(a) >= 2 and a in hl for a in aliases):
                    matched_otype = str(ra.get("object_type") or aid)
                    matched_aid = aid
                    break
        if not matched_aid:
            matched_aid = resolve_asset_for_object(nd["hint"], None, asset_catalog, stage_bindings=stage_bindings)
            matched_otype = matched_otype or matched_aid
        nd["object_type"] = matched_otype
        nd["asset_id"] = matched_aid
        nd["asset_allocations"] = []

    needed_asset_ids: set[str] = set()
    unbound_required_assets: list[dict[str, Any]] = []
    prohibited_bindings: list[dict[str, Any]] = []
    node_by_id = {n["node_id"]: n for n in semantic_nodes}

    if req_assets:
        # Step A: Honor explicit `node_id`-targeted entries & `required_count == 0` prohibitions FIRST!
        unallocated_reqs: list[dict[str, Any]] = []
        for ra in req_assets:
            aid = str(ra.get("asset_id") or "")
            if aid not in asset_catalog:
                aid_resolved = resolve_asset_for_object(ra.get("object_type", ""), aid or None, asset_catalog, stage_bindings=stage_bindings, strict_explicit=bool(aid))
            else:
                aid_resolved = aid
            otype = str(ra.get("object_type") or aid_resolved)
            req_cnt = int(ra.get("required_count", 1))
            target_nid = ra.get("node_id")

            if req_cnt <= 0:
                prohibited_bindings.append({"node_id": target_nid, "object_type": otype, "asset_id": aid_resolved})
                continue
            if aid_resolved not in asset_catalog:
                unbound_required_assets.append({"asset_id": aid_resolved, "object_type": otype, "required_count": req_cnt, "reason": "unknown_asset_id"})
                continue
            needed_asset_ids.add(aid_resolved)

            if target_nid:
                if str(target_nid) in node_by_id:
                    node_by_id[str(target_nid)]["asset_allocations"].append({"asset_id": aid_resolved, "object_type": otype, "count": req_cnt})
                else:
                    unbound_required_assets.append({"asset_id": aid_resolved, "object_type": otype, "required_count": req_cnt, "reason": f"missing_node_id:{target_nid}"})
            else:
                unallocated_reqs.append({"asset_id": aid_resolved, "object_type": otype, "required_count": req_cnt})

        # Step B: Allocate remaining figure-level totals ONLY to semantically matched nodes (NEVER silent fallback to node[0]!)
        for ra in unallocated_reqs:
            aid_r = ra["asset_id"]
            otype = ra["object_type"]
            req_cnt = ra["required_count"]
            matched = [n for n in semantic_nodes if n["object_type"].lower() == otype.lower()]
            if not matched:
                aliases = [str(a).lower() for a in asset_catalog.get(aid_r, {}).get("aliases", [])] + [otype.lower(), aid_r.lower()]
                matched = [
                    n for n in semantic_nodes
                    if n["asset_id"] == aid_r or any(a and len(a) >= 3 and a in n["hint"].lower() for a in aliases)
                ]
            # Subtract any already explicitly allocated count on `matched` nodes
            already = sum(
                int(al["count"])
                for mn in matched
                for al in mn["asset_allocations"]
                if al["asset_id"] == aid_r
            )
            rem_to_place = req_cnt - already
            if rem_to_place < 0:
                unbound_required_assets.append({"asset_id": aid_r, "object_type": otype, "required_count": req_cnt, "reason": "explicit_node_counts_exceed_figure_total"})
                continue
            if rem_to_place == 0:
                continue
            if matched:
                if len(matched) <= rem_to_place:
                    base = rem_to_place // len(matched)
                    rem = rem_to_place % len(matched)
                    for idx, mn in enumerate(matched):
                        c_alloc = base + (1 if idx < rem else 0)
                        if c_alloc > 0:
                            mn["asset_allocations"].append({"asset_id": aid_r, "object_type": otype, "count": c_alloc})
                else:
                    for idx in range(rem_to_place):
                        matched[idx]["asset_allocations"].append({"asset_id": aid_r, "object_type": otype, "count": 1})
            else:
                unbound_required_assets.append({"asset_id": aid_r, "object_type": otype, "required_count": rem_to_place, "reason": "no_semantic_node_match"})
    else:
        for nd in semantic_nodes:
            # Keep existing managed `<use>` allocations when no new `required_assets` were imposed
            if nd["managed_uses"]:
                for u_el in nd["managed_uses"]:
                    u_href = (u_el.get("href") or u_el.get(f"{{{XLINK_NS}}}href") or "").lstrip("#")
                    u_aid = u_el.get("data-asset-id") or u_href.removeprefix("asset-")
                    if u_aid in asset_catalog:
                        needed_asset_ids.add(u_aid)
                        nd["asset_allocations"].append({"asset_id": u_aid, "object_type": nd["object_type"], "count": 1})
            else:
                aid = nd["asset_id"]
                if aid in asset_catalog and asset_catalog[aid].get("source_kind") != "builtin_vector":
                    needed_asset_ids.add(aid)
                    nd["asset_allocations"].append({"asset_id": aid, "object_type": nd["object_type"], "count": 1})

    pal = style_cfg["palette"]
    geom = style_cfg["geometry"]
    typo = style_cfg["typography"]
    conn_cfg = style_cfg["connectors"]

    # Canvas Background
    if bg_rects:
        for bgr in bg_rects:
            _clean_conflicting_style_attrs(bgr, {"fill", "stroke", "stroke-width"})
            bgr.set("fill", pal["canvas_bg"])
            bgr.set("stroke", "none")
            bgr.set("class", "sci-canvas-bg")
    else:
        root.insert(
            0,
            ET.Element(
                f"{{{SVG_NS}}}rect",
                {
                    "id": "sci-canvas-bg",
                    "class": "sci-canvas-bg",
                    "x": f"{vb_x:g}",
                    "y": f"{vb_y:g}",
                    "width": f"{canvas_w:g}",
                    "height": f"{canvas_h:g}",
                    "fill": pal["canvas_bg"],
                },
            ),
        )

    for sr in stage_rects:
        _clean_conflicting_style_attrs(sr, {"fill", "stroke", "stroke-width", "rx", "ry"})
        sr.set("class", "sci-stage-container")
        sr.set("fill", pal["neutral_fill"])
        sr.set("stroke", pal["neutral_stroke"])
        sr.set("stroke-width", f"{geom['container_stroke_width']:g}")
        sr.set("rx", f"{geom['corner_radius'] + 4:g}")
        sr.set("ry", f"{geom['corner_radius'] + 4:g}")

    # Flowchart Connectors (respecting `marker-end="none"`, stripping leftover markers when touching polygon exists!)
    for conn, _ in connectors:
        eff = cascaded.get(conn, {})
        me_raw = (eff.get("marker-end") or conn.get("marker-end") or "").strip()
        ms_raw = (eff.get("marker-start") or conn.get("marker-start") or "").strip()
        hint_c = f"{conn.get('id') or ''} {conn.get('class') or ''}".lower()
        had_end_marker = (bool(me_raw) and me_raw.lower() != "none") or ("arrow" in hint_c and conn not in start_matched_connectors)
        had_start_marker = bool(ms_raw) and ms_raw.lower() != "none"
        has_touching_poly_end = conn in end_matched_connectors
        has_touching_poly_start = conn in start_matched_connectors

        dash = eff.get("stroke-dasharray") or conn.get("stroke-dasharray")
        _clean_conflicting_style_attrs(conn, {"fill", "stroke", "stroke-width", "marker-end", "marker-start", "stroke-dasharray"})
        conn.attrib.pop("marker-end", None)
        conn.attrib.pop("marker-start", None)
        conn.set("class", "sci-connector")
        if local_tag(conn) in {"polyline", "path"}:
            conn.set("fill", "none")
        conn.set("stroke", conn_cfg["stroke_color"])
        conn.set("stroke-width", f"{geom['connector_stroke_width']:g}")
        conn.set("stroke-linecap", conn_cfg["line_cap"])
        conn.set("stroke-linejoin", conn_cfg["line_join"])
        if dash and dash.strip().lower() != "none":
            conn.set("stroke-dasharray", conn_cfg["dashed_dasharray"])
        else:
            conn.attrib.pop("stroke-dasharray", None)

        if had_end_marker and not has_touching_poly_end:
            conn.set("marker-end", "url(#sci-arrow-end)")
        if had_start_marker and not has_touching_poly_start:
            conn.set("marker-start", "url(#sci-arrow-start)")

    for ah in arrowheads:
        _clean_conflicting_style_attrs(ah, {"fill", "stroke", "stroke-width"})
        ah.set("class", "sci-arrowhead")
        ah.set("fill", conn_cfg["stroke_color"])
        ah.set("stroke", "none")

    # Semantic Nodes & Reconciled Per-Slot `<use>` Placement (preserving unrelated `<use>` & converting coordinates via inverse parent matrix!)
    node_text_set: set[ET.Element] = set()
    placed_counts: dict[str, int] = {}
    node_bindings_out: list[dict[str, Any]] = []
    prohibited_pairs = {(p.get("node_id"), p["asset_id"]) for p in prohibited_bindings}

    for nd in semantic_nodes:
        sh = nd["shape"]
        grp = nd["group"]
        nid = nd["node_id"]
        for te in nd["texts"]:
            node_text_set.add(te)

        primary_otype = nd["asset_allocations"][0]["object_type"] if nd["asset_allocations"] else nd["object_type"]
        role_style = _lookup_role_style(primary_otype, style_cfg, fallback_hint=nd["hint"])

        _clean_conflicting_style_attrs(sh, {"fill", "stroke", "stroke-width", "rx", "ry"})
        sh.set("fill", role_style["fill"])
        sh.set("stroke", role_style["stroke"])
        sh.set("stroke-width", f"{geom['node_stroke_width']:g}")
        if local_tag(sh) == "rect":
            sh.set("rx", f"{geom['corner_radius']:g}")
            sh.set("ry", f"{geom['corner_radius']:g}")

        target_container = grp if grp is not None else root
        tag_host = grp if grp is not None else sh
        existing_cls = [c for c in (tag_host.get("class") or "").split() if c != "sci-node"]
        tag_host.set("class", " ".join(["sci-node"] + existing_cls))
        tag_host.set("data-node-id", nid)
        tag_host.set("data-object-type", primary_otype)

        # Remove ONLY confirmed prior managed `sci-asset-instance` `<use>` elements inside this node before placing reconciled slots
        for old_u in nd["managed_uses"]:
            u_par = parent_map.get(old_u)
            if u_par is not None and old_u in list(u_par):
                u_par.remove(old_u)

        expanded_instances: list[tuple[str, str]] = []
        for alloc in nd["asset_allocations"]:
            aid_a = alloc["asset_id"]
            if (nid, aid_a) in prohibited_pairs or (None, aid_a) in prohibited_pairs:
                continue
            if aid_a in asset_catalog:
                for _ in range(int(alloc["count"])):
                    expanded_instances.append((aid_a, alloc["object_type"]))

        slot_records: list[dict[str, Any]] = []
        cnt = len(expanded_instances)
        if cnt > 0:
            w_sbb = nd["bbox"]
            wbx0, wby0, wbx1, wby1 = w_sbb
            wbw = max(24.0, wbx1 - wbx0)
            wbh = max(24.0, wby1 - wby0)
            has_text_inside = any(
                (bboxes.get(t) is not None and wby0 <= 0.5 * (bboxes[t][1] + bboxes[t][3]) <= wby1)
                for t in nd["texts"]
            )
            avail_h = wbh * (0.56 if has_text_inside else 0.82)
            icon_sz, world_coords = _compute_multi_row_icon_grid(
                cnt, wbx0, wby0, wbw, avail_h, float(geom["icon_box_size"]), has_text_below=has_text_inside
            )

            # Convert world slot coordinates into `target_container` local coordinate space via `invert_affine`!
            container_wmat = world_mats.get(target_container, IDENTITY_AFFINE)
            inv_cmat = invert_affine(container_wmat)
            c_scale_x = max(1e-6, math.hypot(container_wmat[0], container_wmat[1]))
            c_scale_y = max(1e-6, math.hypot(container_wmat[2], container_wmat[3]))
            has_rot_or_skew = abs(container_wmat[1]) > 1e-5 or abs(container_wmat[2]) > 1e-5

            sh_idx_in_parent = list(target_container).index(sh) + 1 if sh in list(target_container) else len(target_container)
            for k, ((wx, wy), (inst_aid, inst_otype)) in enumerate(zip(world_coords, expanded_instances)):
                slot_id = f"{nid}__slot_{k + 1:02d}"
                sym_id = asset_catalog[inst_aid]["symbol_id"]
                if has_rot_or_skew:
                    tf_s = affine_to_svg_transform(inv_cmat)
                    use_el = _create_use_element(sym_id, inst_aid, inst_otype, nid, slot_id, wx, wy, icon_sz, icon_sz, transform_str=tf_s)
                else:
                    lx, ly = apply_mat(inv_cmat, wx, wy)
                    lw, lh = icon_sz / c_scale_x, icon_sz / c_scale_y
                    use_el = _create_use_element(sym_id, inst_aid, inst_otype, nid, slot_id, lx, ly, lw, lh)
                target_container.insert(sh_idx_in_parent + k, use_el)
                placed_counts[inst_aid] = placed_counts.get(inst_aid, 0) + 1
                slot_records.append(
                    {
                        "slot_id": slot_id,
                        "asset_id": inst_aid,
                        "object_type": inst_otype,
                        "world_bbox": [round(wx, 2), round(wy, 2), round(wx + icon_sz, 2), round(wy + icon_sz, 2)],
                    }
                )

        node_bindings_out.append(
            {
                "node_id": nid,
                "label": nd["label"],
                "object_type": primary_otype,
                "world_bbox": [round(v, 2) for v in nd["bbox"]],
                "asset_allocations": copy.deepcopy(nd["asset_allocations"]),
                "slots": slot_records,
            }
        )

    # Typography Unification (preserving scientific colors & relative sizes on annotations and signed `dy`/`%` tspans!)
    conn_midpoints = [
        (0.5 * (ep[0][0] + ep[1][0]), 0.5 * (ep[0][1] + ep[1][1]))
        for _, ep in connectors
        if ep is not None
    ]
    for te in text_elems:
        eff = cascaded.get(te, {})
        orig_fs = parse_numeric_px(eff.get("font-size") or te.get("font-size"), float(typo["node_label_size"]))
        tbb = bboxes.get(te)
        tcx, tcy = (0.5 * (tbb[0] + tbb[2]), 0.5 * (tbb[1] + tbb[3])) if tbb else (0.0, 0.0)
        is_top_title = (
            te not in node_text_set
            and tbb is not None
            and (tbb[1] - vb_y) <= canvas_h * 0.18
            and orig_fs >= float(typo["node_label_size"])
        )
        is_near_conn = te not in node_text_set and not is_top_title and any(
            math.hypot(tcx - cm[0], tcy - cm[1]) <= 36.0 for cm in conn_midpoints
        )

        # Preserve scientific color encoding on standalone internal/axis annotations!
        orig_fill = normalize_hex_color(eff.get("fill") or te.get("fill"))
        _clean_conflicting_style_attrs(te, {"font-family", "font-size", "font-weight", "fill", "stroke", "stroke-width"})
        te.attrib.pop("stroke-width", None)
        te.set("stroke", "none")
        te.set("font-family", typo["font_family"])

        if is_top_title:
            target_parent_fs = float(typo["title_size"])
            te.set("class", "sci-figure-title")
            te.set("font-size", f"{target_parent_fs:g}")
            te.set("font-weight", str(typo["title_weight"]))
            te.set("fill", typo["text_color"])
        elif te in node_text_set:
            target_parent_fs = float(typo["node_label_size"])
            te.set("class", "sci-node-label")
            te.set("font-size", f"{target_parent_fs:g}")
            te.set("font-weight", str(typo["label_weight"]))
            te.set("fill", typo["text_color"])
        elif is_near_conn:
            target_parent_fs = float(typo["edge_label_size"])
            te.set("class", "sci-edge-label")
            te.set("font-size", f"{target_parent_fs:g}")
            te.set("font-weight", str(typo["body_weight"]))
            te.set("fill", typo["text_color"])
        else:
            # Separate `.sci-annotation-label`: uses `annotation_size` scaled by original relative prominence & preserves scientific color!
            rel_scale = orig_fs / max(8.0, float(typo["node_label_size"]))
            target_parent_fs = round(float(typo["annotation_size"]) * max(0.75, min(1.25, rel_scale)), 2)
            te.set("class", "sci-annotation-label")
            te.set("font-size", f"{target_parent_fs:g}")
            te.set("font-weight", str(typo["body_weight"]))
            te.set("fill", orig_fill if (orig_fill and orig_fill not in {"#FF00FF"}) else typo["text_color"])

        # Walk nested `<tspan>` tree preserving inherited font sizes, signed `dy` (`-0.35em` = super, `+0.25em` = sub), `%`, and colors!
        def _unify_tspan_subtree(parent_el: ET.Element, cur_parent_orig_fs: float, cur_parent_target_fs: float, cum_dy_px: float) -> float:
            running_dy = cum_dy_px
            for sub in list(parent_el):
                if local_tag(sub) != "tspan":
                    continue
                sub_eff = cascaded.get(sub, {})
                raw_sub_fs_attr = sub.get("font-size") or parse_inline_style(sub.get("style")).get("font-size")
                resolved_orig_sub_fs = parse_numeric_px(
                    raw_sub_fs_attr or sub_eff.get("font-size"),
                    cur_parent_orig_fs,
                    container_px=cur_parent_orig_fs,
                    font_px=cur_parent_orig_fs,
                )
                if sub.get("y") is not None:
                    running_dy = 0.0
                raw_dy = sub.get("dy")
                if raw_dy is not None:
                    dy_px = parse_numeric_px(raw_dy, 0.0, container_px=cur_parent_target_fs, font_px=cur_parent_target_fs)
                    running_dy += dy_px

                bshift = (sub.get("baseline-shift") or sub_eff.get("baseline-shift") or "").strip().lower()
                has_bshift = bool(bshift and bshift not in {"0", "0px", "baseline", "none"})
                is_shifted = has_bshift or abs(running_dy) > 0.5

                sub_orig_fill = normalize_hex_color(sub_eff.get("fill") or sub.get("fill"))
                _clean_conflicting_style_attrs(sub, {"font-family", "font-size", "fill", "stroke", "stroke-width"})
                sub.attrib.pop("stroke", None)
                sub.attrib.pop("stroke-width", None)
                sub.set("font-family", typo["font_family"])
                sub.set("fill", sub_orig_fill if (te not in node_text_set and not is_top_title and sub_orig_fill) else te.get("fill", typo["text_color"]))

                if raw_sub_fs_attr is not None:
                    ratio = resolved_orig_sub_fs / max(4.0, cur_parent_orig_fs)
                    sub_target_fs = round(cur_parent_target_fs * max(0.35, min(1.8, ratio)), 2)
                    sub.set("font-size", f"{sub_target_fs:g}")
                elif is_shifted:
                    sub_target_fs = round(cur_parent_target_fs * 0.75, 2)
                    sub.set("font-size", f"{sub_target_fs:g}")
                else:
                    sub_target_fs = cur_parent_target_fs
                    sub.attrib.pop("font-size", None)

                running_dy = _unify_tspan_subtree(sub, resolved_orig_sub_fs, sub_target_fs, running_dy)
            return running_dy

        _unify_tspan_subtree(te, orig_fs, target_parent_fs, 0.0)

    unified_defs = _build_unified_defs_element(style_cfg, asset_catalog, needed_asset_ids)
    for pdef in preserved_defs_children:
        unified_defs.append(pdef)
    root.insert(0, unified_defs)

    svg_xml = ET.tostring(root, encoding="unicode")
    if "xmlns:xlink=" not in svg_xml:
        svg_xml = svg_xml.replace("<svg ", f'<svg xmlns:xlink="{XLINK_NS}" ', 1)

    after_labels = collect_svg_texts(ET.fromstring(svg_xml))
    meta = {
        "figure_id": fig_plan["figure_id"],
        "operation": fig_plan.get("operation", "keep"),
        "action": "unify_existing",
        "source_svg": str(source_svg_path),
        "layout_orientation": detected_ori,
        "original_node_count": len(semantic_nodes),
        "unified_node_count": len(semantic_nodes),
        "edge_count": len(connectors),
        "original_labels": original_labels,
        "unified_labels": after_labels,
        "required_assets": req_assets,
        "prohibited_bindings": prohibited_bindings,
        "placed_asset_counts": placed_counts,
        "unbound_required_assets": unbound_required_assets,
        "node_bindings": node_bindings_out,
        "viewBox": root.get("viewBox"),
        "image_gen_consumed": any(asset_catalog.get(aid,{}).get("source_kind")=="verified_generated_master"
                                  for aid,qty in placed_counts.items() if qty>0),
    }
    return svg_xml, meta


# ---------------------------------------------------------------------------
# 2. Raster Panel & Hybrid Verified Image-Edit Composer (`unify_raster_panel_svg`)
# ---------------------------------------------------------------------------


def unify_raster_panel_svg(
    source_raster_path: Path,
    fig_plan: dict[str, Any],
    style_cfg: dict[str, Any],
    asset_catalog: dict[str, dict[str, Any]],
    approved_candidate: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Compose a raster or verified AI-edited raster panel into a clean editable SVG WITHOUT:
    - pretending the outer frame is 1 scientific node (`unified_node_count = None` unless explicit slots define nodes),
    - dumping tray icons as fake scientific instances, or
    - stacking `preserve_labels` captions on identical `(x, y)` coordinates!
    """
    from PIL import Image, ImageDraw

    active_raster_path = Path(approved_candidate["approved_png"]) if (approved_candidate and Path(approved_candidate["approved_png"]).is_file()) else source_raster_path
    with Image.open(active_raster_path) as im:
        rgba = im.convert("RGBA")

    # Clear registered `text_free_zones` (`clear_mask_before_overlay: true`) to clean local background so model text NEVER double-renders under SVG labels!
    tf_zones = (approved_candidate or {}).get("text_free_zones") or fig_plan.get("text_free_zones") or []
    pal = style_cfg["palette"]
    bg_rgb = hex_to_rgb(pal["canvas_bg"])
    cleared_any = False
    draw_im = ImageDraw.Draw(rgba)
    for tfz in tf_zones:
        if tfz.get("clear_mask_before_overlay"):
            zx = max(0, int(round(float(tfz.get("x", 0)))))
            zy = max(0, int(round(float(tfz.get("y", 0)))))
            zw = int(round(float(tfz.get("width", tfz.get("w", 0)))))
            zh = int(round(float(tfz.get("height", tfz.get("h", 0)))))
            fill_hex = normalize_hex_color(tfz.get("fill")) or pal["canvas_bg"]
            fr, fg, fb = hex_to_rgb(fill_hex)
            if zw > 0 and zh > 0:
                draw_im.rectangle([zx, zy, min(rgba.width - 1, zx + zw), min(rgba.height - 1, zy + zh)], fill=(fr, fg, fb, 255))
                cleared_any = True

    buf = io.BytesIO()
    rgba.save(buf, format="PNG")
    raw_png_bytes = buf.getvalue()
    img_w, img_h = rgba.size
    uri = f"data:image/png;base64,{base64.b64encode(raw_png_bytes).decode('ascii')}"

    typo = style_cfg["typography"]
    geom = style_cfg["geometry"]
    pad = 24.0
    title_text = str(fig_plan.get("title") or "").strip()
    req_assets: list[dict[str, Any]] = copy.deepcopy(fig_plan.get("required_assets") or [])
    placement_slots: list[dict[str, Any]] = list((approved_candidate or {}).get("placement_slots") or fig_plan.get("placement_slots") or [])
    overlay_labels: list[dict[str, Any]] = list(fig_plan.get("overlay_labels") or [])

    # Non-overlapping caption lines ONLY for explicitly declared captions/preserve_labels not already placed via `overlay_labels`
    overlay_text_strs = {str(ol.get("text") or "").strip() for ol in overlay_labels}
    caption_lines = [
        str(lbl).strip()
        for lbl in (fig_plan.get("preserve_labels") or [])
        if str(lbl).strip() and str(lbl).strip() != title_text and str(lbl).strip() not in overlay_text_strs
    ]
    line_step = float(typo["node_label_size"]) + 7.0
    caption_h = (len(caption_lines) * line_step + 10.0) if caption_lines else 0.0
    header_h = 34.0 if title_text else 0.0

    ori = fig_plan.get("layout_orientation") or style_cfg["layout_rules"]["default_orientation"]
    canvas_w = float(img_w) + pad * 2.0
    canvas_h = float(img_h) + pad * 2.0 + header_h + caption_h

    # Place canonical assets ONLY at explicit `placement_slots` (NEVER fake tray icons!)
    placed_counts: dict[str, int] = {}
    unbound_required_assets: list[dict[str, Any]] = []
    slot_records: list[dict[str, Any]] = []
    needed_assets: set[str] = set()
    for sl in placement_slots:
        aid = str(sl.get("asset_id") or "")
        if aid in asset_catalog:
            needed_assets.add(aid)

    root = ET.Element(
        f"{{{SVG_NS}}}svg",
        {
            "width": f"{canvas_w:g}",
            "height": f"{canvas_h:g}",
            "viewBox": f"0 0 {canvas_w:g} {canvas_h:g}",
            "data-figure-id": fig_plan["figure_id"],
            "data-layout-orientation": ori,
            "data-source-kind": "verified_ai_hybrid" if approved_candidate else "raster_panel",
        },
    )
    root.append(_build_unified_defs_element(style_cfg, asset_catalog, needed_assets))
    ET.SubElement(
        root,
        f"{{{SVG_NS}}}rect",
        {
            "id": "sci-canvas-bg",
            "class": "sci-canvas-bg",
            "x": "0",
            "y": "0",
            "width": f"{canvas_w:g}",
            "height": f"{canvas_h:g}",
            "fill": pal["canvas_bg"],
        },
    )
    if title_text:
        t_el = ET.SubElement(
            root,
            f"{{{SVG_NS}}}text",
            {
                "class": "sci-figure-title",
                "x": f"{pad:g}",
                "y": f"{pad + 14.0:g}",
                "font-family": typo["font_family"],
                "font-size": f"{typo['title_size']:g}",
                "font-weight": str(typo["title_weight"]),
                "fill": typo["text_color"],
                "stroke": "none",
            },
        )
        t_el.text = title_text

    panel_y = pad + header_h
    # Outer container is `sci-raster-frame` + `sci-stage-container`, NOT a fake 1-node `sci-node`!
    frame_g = ET.SubElement(
        root,
        f"{{{SVG_NS}}}g",
        {
            "id": f"frame_{slugify_id(fig_plan['figure_id'])}",
            "class": "sci-raster-frame",
            "data-layer": "verified-ai-artwork" if approved_candidate else "preserved-source-raster",
        },
    )
    ET.SubElement(
        frame_g,
        f"{{{SVG_NS}}}rect",
        {
            "class": "sci-stage-container",
            "x": f"{pad - 4.0:.2f}",
            "y": f"{panel_y - 4.0:.2f}",
            "width": f"{img_w + 8.0:.2f}",
            "height": f"{img_h + 8.0 + caption_h:.2f}",
            "rx": f"{geom['corner_radius']:g}",
            "ry": f"{geom['corner_radius']:g}",
            "fill": pal["canvas_bg"],
            "stroke": pal["primary"],
            "stroke-width": f"{geom['container_stroke_width']:g}",
        },
    )
    ET.SubElement(
        frame_g,
        f"{{{SVG_NS}}}image",
        {
            "x": f"{pad:.2f}",
            "y": f"{panel_y:.2f}",
            "width": f"{img_w:g}",
            "height": f"{img_h:g}",
            "href": uri,
            f"{{{XLINK_NS}}}href": uri,
            "preserveAspectRatio": "xMidYMid meet",
        },
    )

    node_bindings_out: list[dict[str, Any]] = []
    for s_idx, sl in enumerate(placement_slots, start=1):
        aid = str(sl.get("asset_id") or "")
        if aid not in asset_catalog:
            continue
        otype = str(sl.get("object_type") or aid)
        nid = str(sl.get("node_id") or f"slot_node_{s_idx:02d}")
        slot_id = str(sl.get("slot_id") or f"{nid}__slot_{s_idx:02d}")
        sx = pad + float(sl.get("x", 0.0))
        sy = panel_y + float(sl.get("y", 0.0))
        sw = float(sl.get("width", sl.get("w", geom["icon_box_size"])))
        sh = float(sl.get("height", sl.get("h", sw)))
        sym_id = asset_catalog[aid]["symbol_id"]
        slot_g = ET.SubElement(
            frame_g,
            f"{{{SVG_NS}}}g",
            {"class": "sci-node", "data-node-id": nid, "data-object-type": otype},
        )
        slot_g.append(_create_use_element(sym_id, aid, otype, nid, slot_id, sx, sy, sw, sh))
        placed_counts[aid] = placed_counts.get(aid, 0) + 1
        wb = [round(sx, 2), round(sy, 2), round(sx + sw, 2), round(sy + sh, 2)]
        slot_records.append({"slot_id": slot_id, "asset_id": aid, "object_type": otype, "world_bbox": wb})
        node_bindings_out.append(
            {
                "node_id": nid,
                "label": str(sl.get("label") or ""),
                "object_type": otype,
                "world_bbox": wb,
                "asset_allocations": [{"asset_id": aid, "object_type": otype, "count": 1}],
                "slots": [{"slot_id": slot_id, "asset_id": aid, "object_type": otype, "world_bbox": wb}],
            }
        )

    # Check if `req_assets` demanded counts not satisfied by `placement_slots`
    for ra in req_assets:
        aid = str(ra["asset_id"])
        rcnt = int(ra.get("required_count", 1))
        actual = placed_counts.get(aid, 0)
        if rcnt > actual:
            unbound_required_assets.append(
                {
                    "asset_id": aid,
                    "object_type": str(ra.get("object_type") or aid),
                    "required_count": rcnt - actual,
                    "reason": "raster_panel_requires_explicit_placement_slots",
                }
            )

    # Place registered editable `<text>` overlays ONLY inside registered `text_free_zones`!
    tf_rects = [
        (
            float(z.get("x", 0)),
            float(z.get("y", 0)),
            float(z.get("x", 0)) + float(z.get("width", z.get("w", 0))),
            float(z.get("y", 0)) + float(z.get("height", z.get("h", 0))),
        )
        for z in tf_zones
    ]
    for ol in overlay_labels:
        txt = str(ol.get("text") or "").strip()
        if not txt:
            continue
        ox = float(ol.get("x", img_w * 0.5))
        oy = float(ol.get("y", img_h - 10.0))
        in_tf_zone = any(rx0 - 4 <= ox <= rx1 + 4 and ry0 - 4 <= oy <= ry1 + 4 for (rx0, ry0, rx1, ry1) in tf_rects)
        if not in_tf_zone and not ol.get("verified_text_free"):
            # Place cleanly in the caption strip rather than double-rendering on top of unmasked raster text!
            if txt not in caption_lines:
                caption_lines.append(txt)
            continue
        ot_el = ET.SubElement(
            frame_g,
            f"{{{SVG_NS}}}text",
            {
                "class": "sci-node-label",
                "x": f"{pad + ox:.2f}",
                "y": f"{panel_y + oy:.2f}",
                "text-anchor": str(ol.get("anchor") or "middle"),
                "font-family": typo["font_family"],
                "font-size": f"{typo['node_label_size']:g}",
                "font-weight": str(typo["label_weight"]),
                "fill": typo["text_color"],
                "stroke": "none",
            },
        )
        ot_el.text = txt

    # Non-overlapping stacked caption lines below the raster image!
    for c_idx, ml in enumerate(caption_lines):
        cy = panel_y + img_h + 16.0 + c_idx * line_step
        at = ET.SubElement(
            frame_g,
            f"{{{SVG_NS}}}text",
            {
                "class": "sci-annotation-label",
                "x": f"{pad + img_w * 0.5:.2f}",
                "y": f"{cy:.2f}",
                "text-anchor": "middle",
                "font-family": typo["font_family"],
                "font-size": f"{typo['node_label_size']:g}",
                "font-weight": str(typo["label_weight"]),
                "fill": typo["text_color"],
                "stroke": "none",
            },
        )
        at.text = ml

    svg_xml = ET.tostring(root, encoding="unicode")
    if "xmlns:xlink=" not in svg_xml:
        svg_xml = svg_xml.replace("<svg ", f'<svg xmlns:xlink="{XLINK_NS}" ', 1)

    explicit_slot_nodes = len(node_bindings_out) if node_bindings_out else None
    meta = {
        "figure_id": fig_plan["figure_id"],
        "operation": fig_plan.get("operation", "keep"),
        "action": "hybrid_image_edit" if approved_candidate else "unify_raster",
        "source_raster": str(source_raster_path),
        "approved_ai_raster": approved_candidate["approved_png"] if approved_candidate else None,
        "image_gen_consumed": approved_candidate is not None or any(
            asset_catalog.get(aid,{}).get("source_kind")=="verified_generated_master" for aid,qty in placed_counts.items() if qty>0),
        "text_free_zones_cleared": cleared_any,
        "layout_orientation": ori,
        "original_node_count": fig_plan.get("expected_node_count"),
        "unified_node_count": explicit_slot_nodes,
        "edge_count": 0,
        "original_labels": list(fig_plan.get("preserve_labels") or []),
        "unified_labels": collect_svg_texts(root),
        "required_assets": req_assets,
        "placed_asset_counts": placed_counts,
        "unbound_required_assets": unbound_required_assets,
        "node_bindings": node_bindings_out,
        "viewBox": f"0 0 {canvas_w:g} {canvas_h:g}",
    }
    return svg_xml, meta


# ---------------------------------------------------------------------------
# 3. Synthesize New or Replaced Stage SVG (`synthesize_figure_svg`)
# ---------------------------------------------------------------------------


def _segment_intersects_bbox(
    p1: tuple[float, float],
    p2: tuple[float, float],
    bb: tuple[float, float, float, float],
    pad: float = 8.0,
) -> bool:
    rx0, ry0, rx1, ry1 = bb[0] - pad, bb[1] - pad, bb[2] + pad, bb[3] + pad
    for k in range(1, 16):
        t = k / 16.0
        px = p1[0] + (p2[0] - p1[0]) * t
        py = p1[1] + (p2[1] - p1[1]) * t
        if rx0 <= px <= rx1 and ry0 <= py <= ry1:
            return True
    return False


def synthesize_figure_svg(
    fig_plan: dict[str, Any],
    style_cfg: dict[str, Any],
    asset_catalog: dict[str, dict[str, Any]],
    sibling_orientation: str | None = None,
) -> tuple[str, dict[str, Any]]:
    pal = style_cfg["palette"]
    typo = style_cfg["typography"]
    geom = style_cfg["geometry"]
    conn_cfg = style_cfg["connectors"]
    stage_bindings = fig_plan.get("stage_object_bindings") or {}

    ori = fig_plan.get("layout_orientation")
    old_svg_ref = fig_plan.get("old_source") or fig_plan.get("replaces_svg")
    if not ori and old_svg_ref and Path(old_svg_ref).is_file() and Path(old_svg_ref).suffix.lower() == ".svg":
        try:
            from style_and_asset_extractor import analyze_svg_structure_for_evidence

            ori = analyze_svg_structure_for_evidence(Path(old_svg_ref))["detected_orientation"]
        except Exception:
            pass
    ori = ori or sibling_orientation or style_cfg["layout_rules"]["default_orientation"]

    nodes: list[dict[str, Any]] = copy.deepcopy(fig_plan.get("nodes") or [])
    if not nodes:
        raise ValueError(f"Figure '{fig_plan['figure_id']}' ({fig_plan.get('action')}) requires explicit `nodes` topology.")
    edges: list[dict[str, Any]] = copy.deepcopy(fig_plan.get("edges") or [])

    seen_nids: set[str] = set()
    for idx, nd in enumerate(nodes, start=1):
        nid = str(nd.get("id") or f"n{idx}")
        if nid in seen_nids:
            nid = f"{nid}_{idx}"
        seen_nids.add(nid)
        nd["id"] = nid

    # Reconcile Per-Node Allocations FIRST (preserving explicit `3/1` counts!), then unallocated figure totals!
    req_assets: list[dict[str, Any]] = copy.deepcopy(fig_plan.get("required_assets") or [])
    unbound_required_assets: list[dict[str, Any]] = []
    prohibited_bindings: list[dict[str, Any]] = []

    for nd in nodes:
        nd["asset_allocations"] = []
        if nd.get("explicit_count") or not req_assets:
            c0 = int(nd.get("asset_count", 1))
            aid0 = str(nd.get("asset_id") or "")
            if aid0 and aid0 not in asset_catalog:
                aid0 = resolve_asset_for_object(nd.get("object_type", ""), aid0, asset_catalog, stage_bindings=stage_bindings, strict_explicit=True)
            if c0 > 0 and aid0:
                if aid0 in asset_catalog:
                    nd["asset_allocations"].append({"asset_id": aid0, "object_type": str(nd.get("object_type") or aid0), "count": c0})
                else:
                    unbound_required_assets.append({"asset_id": aid0, "object_type": str(nd.get("object_type") or aid0), "required_count": c0, "reason": "unknown_node_asset_id"})
            elif c0 == 0 and aid0:
                prohibited_bindings.append({"node_id": nd["id"], "object_type": str(nd.get("object_type") or aid0), "asset_id": aid0})

    node_by_id = {str(nd["id"]): nd for nd in nodes}
    for ra in req_assets:
        raw_aid = str(ra.get("asset_id") or "")
        aid = raw_aid if raw_aid in asset_catalog else resolve_asset_for_object(
            ra.get("object_type", ""), raw_aid or None, asset_catalog, stage_bindings=stage_bindings, strict_explicit=bool(raw_aid)
        )
        otype = str(ra.get("object_type") or aid)
        rcnt = int(ra.get("required_count", 1))
        target_nid = ra.get("node_id")
        if rcnt <= 0:
            prohibited_bindings.append({"node_id": target_nid, "object_type": otype, "asset_id": aid})
            # Strip any matching default allocation if prohibited
            for nd in nodes:
                if target_nid is None or nd["id"] == str(target_nid):
                    nd["asset_allocations"] = [a for a in nd["asset_allocations"] if a["asset_id"] != aid]
            continue
        if aid not in asset_catalog:
            unbound_required_assets.append({"asset_id": aid, "object_type": otype, "required_count": rcnt, "reason": "unknown_asset_id"})
            continue

        if target_nid:
            if str(target_nid) in node_by_id:
                t_nd = node_by_id[str(target_nid)]
                already_n = sum(int(a["count"]) for a in t_nd["asset_allocations"] if a["asset_id"] == aid)
                if rcnt > already_n:
                    t_nd["asset_allocations"].append({"asset_id": aid, "object_type": otype, "count": rcnt - already_n})
            else:
                unbound_required_assets.append({"asset_id": aid, "object_type": otype, "required_count": rcnt, "reason": f"missing_node_id:{target_nid}"})
            continue

        matched = [n for n in nodes if str(n.get("object_type", "")).lower() == otype.lower()]
        if not matched:
            matched = [n for n in nodes if n.get("asset_id") == aid or otype.lower() in str(n.get("label", "")).lower()]
        already = sum(int(a["count"]) for mn in matched for a in mn["asset_allocations"] if a["asset_id"] == aid)
        rem_cnt = rcnt - already
        if rem_cnt == 0:
            continue
        if rem_cnt < 0:
            unbound_required_assets.append({"asset_id": aid, "object_type": otype, "required_count": rcnt, "reason": "explicit_node_counts_exceed_figure_total"})
            continue
        # Distribute remaining count ONLY across matched nodes without conflicting explicit_count!
        flexible = [n for n in matched if not n.get("explicit_count")] or matched
        if flexible:
            base = rem_cnt // len(flexible)
            rem = rem_cnt % len(flexible)
            for i, mn in enumerate(flexible):
                c_alloc = base + (1 if i < rem else 0)
                if c_alloc > 0:
                    mn["asset_allocations"].append({"asset_id": aid, "object_type": otype, "count": c_alloc})
        else:
            unbound_required_assets.append({"asset_id": aid, "object_type": otype, "required_count": rem_cnt, "reason": "no_semantic_node_match"})

    # TrueType Glyph-Measured Card Sizing & Multi-Row Bounded Icon Zones (Zero 340px Clipping Cap!)
    icon_sz = float(geom["icon_box_size"])
    min_w = float(geom["node_min_width"])
    min_h = float(geom["node_min_height"])
    gap_x = float(geom["node_gap_x"])
    gap_y = float(geom["node_gap_y"])
    pad = float(geom["canvas_padding"])
    title_text = str(fig_plan.get("title") or "").strip()
    has_self_or_skip = any(
        str(e.get("from")) == str(e.get("to"))
        or abs(
            next((i for i, n in enumerate(nodes) if n["id"] == str(e.get("to"))), 0)
            - next((i for i, n in enumerate(nodes) if n["id"] == str(e.get("from"))), 0)
        ) > 1
        for e in edges
    )
    # Reserve room for every supplied edge label before node coordinates are frozen.
    # This keeps the scientific qualifiers selectable and prevents later node fills hiding them.
    edge_fs = float(typo["edge_label_size"])
    title_fs = float(typo["title_size"])
    label_fs = float(typo["node_label_size"])
    sub_fs = float(typo["sublabel_size"])
    sub_advance = max(15.5, 0.35 * label_fs + 1.06 * sub_fs + 3)
    edge_widths = [measure_text_px(str(e.get("label") or ""), edge_fs, bold=False) * 1.12 for e in edges]
    max_edge_w = max(edge_widths, default=0.0)
    node_index = {n["id"]: i for i, n in enumerate(nodes)}
    long_edges = [idx for idx,e in enumerate(edges)
                  if abs(node_index.get(str(e.get("from")),0)-node_index.get(str(e.get("to")),0))>1]
    bypass_label_w = max((edge_widths[i] for i in long_edges),default=0.0)
    lane_pitch = max(18.0, edge_fs*1.45)
    bypass_extent = (max(0,len(long_edges)-1)*lane_pitch + 34.0) if long_edges else 0
    arch_clearance = max(48.0, bypass_extent+edge_fs+7.0) if has_self_or_skip else 10.0
    top_offset = pad + (max(36.0, title_fs*1.6) if title_text else 8.0) + arch_clearance
    if ori != "vertical" and max_edge_w:
        gap_x = max(gap_x, max_edge_w+28.0)
    if max_edge_w:
        gap_y = max(gap_y,edge_fs*2.3+19.0)

    for nd in nodes:
        lbl = str(nd.get("label") or "")
        sub = str(nd.get("sublabel") or "")
        cnt = sum(int(a["count"]) for a in nd.get("asset_allocations", []))
        lbl_w = measure_text_px(lbl, float(typo["node_label_size"]), bold=True)
        sub_w = measure_text_px(sub, float(typo["sublabel_size"]), bold=False) if sub else 0.0
        text_px = max(lbl_w, sub_w) + 36.0

        cols_row = min(cnt, 4) if cnt > 0 else 0
        rows_cnt = math.ceil(cnt / 4) if cnt > 0 else 0
        target_isz = round(icon_sz * 0.82, 2)
        icons_px = (cols_row * target_isz + max(0, cols_row - 1) * 6.0 + 30.0) if cnt > 0 else 0.0
        icon_zone_h = (rows_cnt * target_isz + max(0, rows_cnt - 1) * 5.0 + 12.0) if cnt > 0 else 0.0
        text_zone_h = max(44.0 if sub else 28.0, label_fs*1.20 + (sub_advance+sub_fs*.28 if sub else 0) + 12.0)
        nd["_text_h"] = text_zone_h
        nd["_w"] = max(min_w, text_px, icons_px)
        if ori=="vertical" and long_edges and max_edge_w:
            # Keep adjacent-edge annotation extents inside the column, away from curved bypass lanes.
            nd["_w"] = max(nd["_w"], 2*(max_edge_w+31.0))
        nd["_h"] = max(min_h, icon_zone_h + text_zone_h + 14.0)

    n_count = len(nodes)
    title_min_w = (measure_text_px(title_text, float(typo["title_size"]), bold=True) + pad * 2.0) if title_text else 0.0

    if ori == "vertical":
        col_w = max(nd["_w"] for nd in nodes)
        cur_y = top_offset
        left_gutter = max(arch_clearance, bypass_extent+bypass_label_w+18.0)
        cx = max(pad + col_w * 0.5 + left_gutter, title_min_w * 0.5, pad+150.0, pad+max_edge_w+30)
        for nd in nodes:
            nd["_x"] = cx - nd["_w"] * 0.5
            nd["_y"] = cur_y
            cur_y += nd["_h"] + gap_y
        canvas_w = max(cx + pad + max(col_w*.5, max_edge_w+30), title_min_w)
        canvas_h = cur_y - gap_y + pad + 16.0
    elif ori == "grid":
        cols = int(fig_plan.get("grid_cols") or max(2, math.ceil(math.sqrt(n_count))))
        rows = math.ceil(n_count / cols)
        cell_w = max(nd["_w"] for nd in nodes)
        cell_h = max(nd["_h"] for nd in nodes)
        for idx, nd in enumerate(nodes):
            r = idx // cols
            c = idx % cols
            nd["_x"] = pad + c * (cell_w + gap_x) + (cell_w - nd["_w"]) * 0.5
            nd["_y"] = top_offset + r * (cell_h + gap_y) + (cell_h - nd["_h"]) * 0.5
        canvas_w = max(title_min_w, pad * 2.0 + cols * cell_w + max(0, cols - 1) * gap_x)
        canvas_h = top_offset + pad + rows * cell_h + max(0, rows - 1) * gap_y
    else:
        row_h = max(nd["_h"] for nd in nodes)
        cur_x = pad
        cy = top_offset + row_h * 0.5 + 8.0
        for nd in nodes:
            nd["_x"] = cur_x
            nd["_y"] = cy - nd["_h"] * 0.5
            cur_x += nd["_w"] + gap_x
        canvas_w = max(400.0, title_min_w, cur_x - gap_x + pad + (36.0 if has_self_or_skip else 0.0))
        canvas_h = max(185.0, cy + row_h * 0.5 + pad + 18.0)

    needed_assets: set[str] = {
        alloc["asset_id"]
        for nd in nodes
        for alloc in nd.get("asset_allocations", [])
        if alloc["asset_id"] in asset_catalog
    }

    root = ET.Element(
        f"{{{SVG_NS}}}svg",
        {
            "width": f"{canvas_w:g}",
            "height": f"{canvas_h:g}",
            "viewBox": f"0 0 {canvas_w:g} {canvas_h:g}",
            "data-figure-id": fig_plan["figure_id"],
            "data-layout-orientation": ori,
        },
    )
    root.append(_build_unified_defs_element(style_cfg, asset_catalog, needed_assets))
    ET.SubElement(
        root,
        f"{{{SVG_NS}}}rect",
        {
            "id": "sci-canvas-bg",
            "class": "sci-canvas-bg",
            "x": "0",
            "y": "0",
            "width": f"{canvas_w:g}",
            "height": f"{canvas_h:g}",
            "fill": pal["canvas_bg"],
        },
    )
    if title_text:
        t_el = ET.SubElement(
            root,
            f"{{{SVG_NS}}}text",
            {
                "class": "sci-figure-title",
                "x": f"{pad:g}",
                "y": f"{pad + 14.0:g}",
                "font-family": typo["font_family"],
                "font-size": f"{typo['title_size']:g}",
                "font-weight": str(typo["title_weight"]),
                "fill": typo["text_color"],
                "stroke": "none",
            },
        )
        t_el.text = title_text

    # Obstacle-Aware Connector Routing (Self-loops, Reciprocal Parallel Lanes & Skipped-Node Bypass Arches!)
    edges_g = ET.SubElement(root, f"{{{SVG_NS}}}g", {"class": "sci-edges-layer"})
    rendered_edges = 0
    unresolved_edges: list[dict[str, str]] = []
    directed_pairs = {(str(e.get("from")), str(e.get("to"))) for e in edges}
    msz = max(5.0, float(conn_cfg.get("marker_size", 7.0)))
    head_len = msz * 1.28
    head_half_w = msz * 0.65

    def _emit_arrowhead(tip_x: float, tip_y: float, dir_ux: float, dir_uy: float, edge_id: str, role: str = "end") -> None:
        bx, by = tip_x - dir_ux * head_len, tip_y - dir_uy * head_len
        px, py = -dir_uy * head_half_w, dir_ux * head_half_w
        ET.SubElement(
            edges_g,
            f"{{{SVG_NS}}}polygon",
            {
                "class": "sci-arrowhead",
                "data-edge-id": edge_id,
                "data-arrow-role": role,
                "points": f"{tip_x:.2f},{tip_y:.2f} {bx + px:.2f},{by + py:.2f} {bx - px:.2f},{by - py:.2f}",
                "fill": conn_cfg["stroke_color"],
                "stroke": "none",
            },
        )

    bypass_lane_idx = 0
    for eidx, ed in enumerate(edges, start=1):
        uid = str(ed.get("from"))
        vid = str(ed.get("to"))
        u = node_by_id.get(uid)
        v = node_by_id.get(vid)
        if not u or not v:
            unresolved_edges.append({"from": uid, "to": vid})
            continue
        rendered_edges += 1
        edge_dom_id = f"edge_{eidx:02d}"
        is_dashed = str(ed.get("style", "solid")).lower() == "dashed"
        is_bidir = bool(ed.get("bidirectional", False))

        # Case A: Self-Loop (`u == v`)
        if uid == vid:
            sx = u["_x"] + u["_w"] * 0.35
            sy = u["_y"]
            tx = u["_x"] + u["_w"] * 0.68
            ty = u["_y"] - 1.5
            loop_h = 34.0
            c1x, c1y = sx - 14.0, sy - loop_h
            c2x, c2y = tx + 14.0, sy - loop_h
            # End tangent from (c2x, c2y) -> (tx, ty)
            tdx, tdy = tx - c2x, ty - c2y
            tlen = max(1e-6, math.hypot(tdx, tdy))
            tux, tuy = tdx / tlen, tdy / tlen
            end_sx, end_sy = tx - tux * (head_len * 0.8), ty - tuy * (head_len * 0.8)
            p_attrs = {
                "id": edge_dom_id,
                "class": "sci-connector",
                "data-from": uid,
                "data-to": vid,
                "d": f"M {sx:.2f} {sy:.2f} C {c1x:.2f} {c1y:.2f}, {c2x:.2f} {c2y:.2f}, {end_sx:.2f} {end_sy:.2f}",
                "fill": "none",
                "stroke": conn_cfg["stroke_color"],
                "stroke-width": f"{geom['connector_stroke_width']:g}",
                "stroke-linecap": conn_cfg["line_cap"],
                "stroke-linejoin": conn_cfg["line_join"],
            }
            if is_dashed:
                p_attrs["stroke-dasharray"] = conn_cfg["dashed_dasharray"]
            ET.SubElement(edges_g, f"{{{SVG_NS}}}path", p_attrs)
            _emit_arrowhead(tx, ty, tux, tuy, edge_dom_id)
            lbl_pos = (u["_x"] + u["_w"] * 0.5, sy - loop_h - 4.0)
        else:
            ucx, ucy = u["_x"] + u["_w"] * 0.5, u["_y"] + u["_h"] * 0.5
            vcx, vcy = v["_x"] + v["_w"] * 0.5, v["_y"] + v["_h"] * 0.5
            dx, dy = vcx - ucx, vcy - ucy
            has_reciprocal = (vid, uid) in directed_pairs
            lane_offset = (11.0 if uid < vid else -11.0) if has_reciprocal else 0.0

            if abs(dx) >= abs(dy):
                sgn = 1.0 if dx >= 0 else -1.0
                x1 = u["_x"] + (u["_w"] if sgn > 0 else 0.0)
                y1 = ucy + lane_offset
                tip_x = v["_x"] + (0.0 if sgn > 0 else v["_w"]) - sgn * 1.5
                tip_y = vcy + lane_offset
            else:
                sgn = 1.0 if dy >= 0 else -1.0
                x1 = ucx + lane_offset
                y1 = u["_y"] + (u["_h"] if sgn > 0 else 0.0)
                tip_x = vcx + lane_offset
                tip_y = v["_y"] + (0.0 if sgn > 0 else v["_h"]) - sgn * 1.5

            # Check whether straight line `(x1, y1) -> (tip_x, tip_y)` slices through any intermediate obstacle node!
            blocking_nodes = [
                w for w in nodes
                if w["id"] not in {uid, vid}
                and _segment_intersects_bbox((x1, y1), (tip_x, tip_y), (w["_x"], w["_y"], w["_x"] + w["_w"], w["_y"] + w["_h"]), pad=6.0)
            ]

            if blocking_nodes:
                bypass_lane_idx += 1
                arch_dist = 34.0 + (bypass_lane_idx - 1) * lane_pitch
                if abs(dx) >= abs(dy):
                    min_top_y = min([u["_y"], v["_y"]] + [w["_y"] for w in blocking_nodes])
                    u_has_self = (uid, uid) in directed_pairs
                    v_has_self = (vid, vid) in directed_pairs
                    sgn_x = 1.0 if dx >= 0 else -1.0
                    sx = (
                        min(u["_x"] + u["_w"] - 18.0, max(ucx + 76.0, u["_x"] + u["_w"] * 0.78))
                        if (u_has_self and sgn_x > 0)
                        else (max(u["_x"] + 18.0, min(ucx - 76.0, u["_x"] + u["_w"] * 0.22)) if u_has_self else ucx)
                    )
                    tx = (
                        max(v["_x"] + 18.0, min(vcx - 76.0, v["_x"] + v["_w"] * 0.22))
                        if (v_has_self and sgn_x > 0)
                        else (min(v["_x"] + v["_w"] - 18.0, max(vcx + 76.0, v["_x"] + v["_w"] * 0.78)) if v_has_self else vcx)
                    )
                    sy = u["_y"]
                    ty = v["_y"] - 1.5
                    ctrl_y = min_top_y - arch_dist
                    c1x, c1y = sx + (tx - sx) * 0.22, ctrl_y
                    c2x, c2y = sx + (tx - sx) * 0.78, ctrl_y
                    lbl_pos = (0.5 * (sx + tx), ctrl_y - 4.0)
                else:
                    min_left_x = min([u["_x"], v["_x"]] + [w["_x"] for w in blocking_nodes])
                    sx, sy = u["_x"], ucy
                    tx, ty = v["_x"] - 1.5, vcy
                    ctrl_x = min_left_x - arch_dist
                    c1x, c1y = ctrl_x, sy + (ty - sy) * 0.22
                    c2x, c2y = ctrl_x, sy + (ty - sy) * 0.78
                    lbl_pos = (ctrl_x-9.0-edge_widths[eidx-1]*.5, 0.5*(sy+ty)+edge_fs*.32)

                tdx, tdy = tx - c2x, ty - c2y
                tlen = max(1e-6, math.hypot(tdx, tdy))
                tux, tuy = tdx / tlen, tdy / tlen
                end_sx, end_sy = tx - tux * (head_len * 0.82), ty - tuy * (head_len * 0.82)
                start_sx, start_sy = sx, sy
                if is_bidir:
                    sdx, sdy = c1x - sx, c1y - sy
                    slen = max(1e-6, math.hypot(sdx, sdy))
                    sux, suy = sdx / slen, sdy / slen
                    start_sx, start_sy = sx + sux * (head_len * 0.82), sy + suy * (head_len * 0.82)

                p_attrs = {
                    "id": edge_dom_id,
                    "class": "sci-connector",
                    "data-from": uid,
                    "data-to": vid,
                    "d": f"M {start_sx:.2f} {start_sy:.2f} C {c1x:.2f} {c1y:.2f}, {c2x:.2f} {c2y:.2f}, {end_sx:.2f} {end_sy:.2f}",
                    "fill": "none",
                    "stroke": conn_cfg["stroke_color"],
                    "stroke-width": f"{geom['connector_stroke_width']:g}",
                    "stroke-linecap": conn_cfg["line_cap"],
                    "stroke-linejoin": conn_cfg["line_join"],
                }
                if is_dashed:
                    p_attrs["stroke-dasharray"] = conn_cfg["dashed_dasharray"]
                ET.SubElement(edges_g, f"{{{SVG_NS}}}path", p_attrs)
                _emit_arrowhead(tx, ty, tux, tuy, edge_dom_id, role="end")
                if is_bidir:
                    _emit_arrowhead(sx, sy, -sux, -suy, edge_dom_id, role="start")
            else:
                seg_dx, seg_dy = tip_x - x1, tip_y - y1
                seg_len = max(1.0, math.hypot(seg_dx, seg_dy))
                ux, uy = seg_dx / seg_len, seg_dy / seg_len
                shaft_end_x = tip_x - ux * (head_len * 0.82)
                shaft_end_y = tip_y - uy * (head_len * 0.82)
                shaft_start_x = (x1 + ux * (head_len * 0.82)) if is_bidir else x1
                shaft_start_y = (y1 + uy * (head_len * 0.82)) if is_bidir else y1

                p_attrs = {
                    "id": edge_dom_id,
                    "class": "sci-connector",
                    "data-from": uid,
                    "data-to": vid,
                    "d": f"M {shaft_start_x:.2f} {shaft_start_y:.2f} L {shaft_end_x:.2f} {shaft_end_y:.2f}",
                    "fill": "none",
                    "stroke": conn_cfg["stroke_color"],
                    "stroke-width": f"{geom['connector_stroke_width']:g}",
                    "stroke-linecap": conn_cfg["line_cap"],
                    "stroke-linejoin": conn_cfg["line_join"],
                }
                if is_dashed:
                    p_attrs["stroke-dasharray"] = conn_cfg["dashed_dasharray"]
                ET.SubElement(edges_g, f"{{{SVG_NS}}}path", p_attrs)
                _emit_arrowhead(tip_x, tip_y, ux, uy, edge_dom_id, role="end")
                if is_bidir:
                    _emit_arrowhead(x1, y1, -ux, -uy, edge_dom_id, role="start")
                if abs(dy)>abs(dx):
                    # Put reciprocal labels on opposite sides of the vertical connector.
                    side = -1 if lane_offset < 0 else 1
                    lbl_pos = (0.5*(x1+tip_x)+side*(9.0+edge_widths[eidx-1]*.5),0.5*(y1+tip_y)+edge_fs*.32)
                else:
                    lbl_pos = (0.5*(x1+tip_x),0.5*(y1+tip_y)+(-max(8.,edge_fs*.45) if lane_offset<=0 else edge_fs+5.))

        elbl = str(ed.get("label") or "").strip()
        if elbl:
            et = ET.SubElement(
                edges_g,
                f"{{{SVG_NS}}}text",
                {
                    "class": "sci-edge-label",
                    "x": f"{lbl_pos[0]:.2f}",
                    "y": f"{lbl_pos[1]:.2f}",
                    "text-anchor": "middle",
                    "font-family": typo["font_family"],
                    "font-size": f"{typo['edge_label_size']:g}",
                    "font-weight": str(typo["body_weight"]),
                    "fill": typo["text_color"],
                    "stroke": "none",
                },
            )
            et.text = elbl

    nodes_g = ET.SubElement(root, f"{{{SVG_NS}}}g", {"class": "sci-nodes-layer"})
    placed_counts: dict[str, int] = {}
    node_bindings_out: list[dict[str, Any]] = []

    for nd in nodes:
        nid = str(nd["id"])
        primary_role = str(nd.get("role") or nd.get("object_type") or "default")
        role_style = _lookup_role_style(primary_role, style_cfg, fallback_hint=str(nd.get("label") or ""))
        nx, ny, nw, nh = nd["_x"], nd["_y"], nd["_w"], nd["_h"]
        ng = ET.SubElement(
            nodes_g,
            f"{{{SVG_NS}}}g",
            {
                "id": slugify_id(nid),
                "class": "sci-node",
                "data-node-id": nid,
                "data-object-type": str(nd.get("object_type") or "module"),
                "data-role": primary_role,
            },
        )
        ET.SubElement(
            ng,
            f"{{{SVG_NS}}}rect",
            {
                "class": "sci-node-box",
                "x": f"{nx:.2f}",
                "y": f"{ny:.2f}",
                "width": f"{nw:.2f}",
                "height": f"{nh:.2f}",
                "rx": f"{geom['corner_radius']:g}",
                "ry": f"{geom['corner_radius']:g}",
                "fill": role_style["fill"],
                "stroke": role_style["stroke"],
                "stroke-width": f"{geom['node_stroke_width']:g}",
            },
        )

        expanded_instances: list[tuple[str, str]] = []
        for alloc in nd.get("asset_allocations", []):
            if alloc["asset_id"] in asset_catalog:
                for _ in range(int(alloc["count"])):
                    expanded_instances.append((alloc["asset_id"], alloc["object_type"]))
        cnt = len(expanded_instances)
        sub_txt = str(nd.get("sublabel") or "").strip()
        text_h_reserve = nd["_text_h"]
        slot_records: list[dict[str, Any]] = []

        if cnt > 0:
            avail_icon_h = max(24.0, nh - text_h_reserve - 10.0)
            isz, coords = _compute_multi_row_icon_grid(
                cnt, nx, ny + 4.0, nw, avail_icon_h, round(icon_sz * 0.82, 2), has_text_below=True
            )
            max_iy = ny + 10.0
            for k, ((ix, iy), (inst_aid, inst_otype)) in enumerate(zip(coords, expanded_instances)):
                slot_id = f"{nid}__slot_{k + 1:02d}"
                sym_id = asset_catalog[inst_aid]["symbol_id"]
                ng.append(_create_use_element(sym_id, inst_aid, inst_otype, nid, slot_id, ix, iy, isz, isz))
                placed_counts[inst_aid] = placed_counts.get(inst_aid, 0) + 1
                max_iy = max(max_iy, iy + isz)
                slot_records.append(
                    {
                        "slot_id": slot_id,
                        "asset_id": inst_aid,
                        "object_type": inst_otype,
                        "world_bbox": [round(ix, 2), round(iy, 2), round(ix + isz, 2), round(iy + isz, 2)],
                    }
                )
            lbl_y = max_iy + max(18.5 if sub_txt else 21., label_fs + 5.)
        else:
            lbl_y = ny + nh*.5 + label_fs*.33 - (.5*sub_advance if sub_txt else 0.)

        lbl_el = ET.SubElement(
            ng,
            f"{{{SVG_NS}}}text",
            {
                "class": "sci-node-label",
                "x": f"{nx + nw * 0.5:.2f}",
                "y": f"{lbl_y:.2f}",
                "text-anchor": "middle",
                "font-family": typo["font_family"],
                "font-size": f"{typo['node_label_size']:g}",
                "font-weight": str(typo["label_weight"]),
                "fill": typo["text_color"],
                "stroke": "none",
            },
        )
        lbl_el.text = str(nd.get("label") or "")

        if sub_txt:
            sub_el = ET.SubElement(
                ng,
                f"{{{SVG_NS}}}text",
                {
                    "class": "sci-node-sublabel",
                    "x": f"{nx + nw * 0.5:.2f}",
                    "y": f"{lbl_y + sub_advance:.2f}",
                    "text-anchor": "middle",
                    "font-family": typo["font_family"],
                    "font-size": f"{typo['sublabel_size']:g}",
                    "font-weight": str(typo["body_weight"]),
                    "fill": pal.get("text_secondary", "#475569"),
                    "stroke": "none",
                },
            )
            sub_el.text = sub_txt

        node_bindings_out.append(
            {
                "node_id": nid,
                "label": str(nd.get("label") or ""),
                "object_type": str(nd.get("object_type") or "module"),
                "world_bbox": [round(nx, 2), round(ny, 2), round(nx + nw, 2), round(ny + nh, 2)],
                "asset_allocations": copy.deepcopy(nd.get("asset_allocations", [])),
                "slots": slot_records,
            }
        )

    svg_xml = ET.tostring(root, encoding="unicode")
    if "xmlns:xlink=" not in svg_xml:
        svg_xml = svg_xml.replace("<svg ", f'<svg xmlns:xlink="{XLINK_NS}" ', 1)

    meta = {
        "figure_id": fig_plan["figure_id"],
        "operation": fig_plan.get("operation", "add"),
        "action": fig_plan.get("action", "synthesize_new"),
        "layout_orientation": ori,
        "original_node_count": len(nodes),
        "unified_node_count": len(nodes),
        "edge_count": rendered_edges,
        "unresolved_edges": unresolved_edges,
        "original_labels": list(fig_plan.get("preserve_labels") or []),
        "unified_labels": collect_svg_texts(root),
        "required_assets": req_assets,
        "prohibited_bindings": prohibited_bindings,
        "placed_asset_counts": placed_counts,
        "unbound_required_assets": unbound_required_assets,
        "node_bindings": node_bindings_out,
        "viewBox": f"0 0 {canvas_w:g} {canvas_h:g}",
        "image_gen_consumed": any(
            asset_catalog.get(aid, {}).get("source_kind") == "verified_generated_master" for aid in placed_counts
        ),
    }
    return svg_xml, meta


# ---------------------------------------------------------------------------
# 4. Feature-Gated `<use>` Expansion & Capable-Backend-First High-DPI PNG Renderer
# ---------------------------------------------------------------------------


def prepare_svg_for_rasterization(
    svg_xml: str,
    flatten_gradients_for_mupdf: bool = True,
    materialize_line_markers: bool = True,
    normalize_centered_tspans: bool = True,
) -> str:
    """Feature-gated render clone builder:
    - Expands `<use href="#..."/>` using exact `compute_viewport_matrix` (`viewBox` + `preserveAspectRatio` —
      NEVER stretching non-square `<symbol>`s!), viewport `<clipPath>`, cascaded style context, cycle detection,
      and collision-free prefixed clone IDs (retaining `<symbol>` defs until all nested `<use>` passes finish!).
    - Inserts materialized `<line marker-end>` arrowheads right after `<line>` inside the **same parent `<g>`**
      so parent transforms and exact z/paint order are 100% preserved!
    """
    root = ET.fromstring(svg_xml)
    cascaded, _ = compute_cascaded_styles(root)

    root_defs: ET.Element | None = None
    for ch in list(root):
        if local_tag(ch) == "defs":
            root_defs = ch
            break
    if root_defs is None:
        root_defs = ET.Element(f"{{{SVG_NS}}}defs")
        root.insert(0, root_defs)

    hoisted_ids: set[str] = {str(el.get("id")) for el in list(root_defs) if el.get("id")}
    for el in list(root.iter()):
        if local_tag(el) == "symbol":
            for sch in list(el):
                if local_tag(sch) == "defs":
                    for d_item in list(sch):
                        did = d_item.get("id")
                        if not did or did not in hoisted_ids:
                            root_defs.insert(0, copy.deepcopy(d_item))
                            if did:
                                hoisted_ids.add(str(did))
                    el.remove(sch)

    defs_by_id: dict[str, ET.Element] = {
        str(el.get("id")): el for el in root.iter() if el.get("id") and el is not root
    }

    clone_seq = 0
    for _ in range(12):
        parent_map: dict[ET.Element, ET.Element] = {}
        uses_to_expand: list[tuple[ET.Element, set[str]]] = []

        def _collect_visible_uses(node: ET.Element, active_targets: set[str]) -> None:
            if local_tag(node) in {"defs", "symbol", "marker", "clipPath", "mask", "pattern"}:
                return
            chain_here = set(active_targets)
            src_sym = node.get("data-expanded-from")
            if src_sym:
                chain_here.add(src_sym)
            for ch in list(node):
                parent_map[ch] = node
                if local_tag(ch) == "use":
                    uses_to_expand.append((ch, chain_here))
                else:
                    _collect_visible_uses(ch, chain_here)

        _collect_visible_uses(root, set())
        if not uses_to_expand:
            break

        expanded_any = False
        for u_el, ancestor_targets in uses_to_expand:
            href = (u_el.get("href") or u_el.get(f"{{{XLINK_NS}}}href") or u_el.get("xlink:href") or "").strip()
            if not href.startswith("#"):
                continue
            tid = href[1:]
            if tid in ancestor_targets:
                # Cycle detected -> remove cyclic `<use>` safely
                host = parent_map.get(u_el)
                if host is not None:
                    host.remove(u_el)
                continue
            target = defs_by_id.get(tid)
            host = parent_map.get(u_el)
            if target is None or host is None:
                continue

            clone_seq += 1
            ux = parse_numeric_px(u_el.get("x"), 0.0)
            uy = parse_numeric_px(u_el.get("y"), 0.0)
            uw = parse_numeric_px(u_el.get("width"), 0.0)
            uh = parse_numeric_px(u_el.get("height"), 0.0)
            u_tf = parse_transform_matrix(u_el.get("transform"))

            outer_g = ET.Element(f"{{{SVG_NS}}}g", {"data-expanded-from": tid})
            u_eff = cascaded.get(u_el, {})
            for prop in PRESENTATION_SVG_PROPS:
                if u_el.get(prop) is not None:
                    outer_g.set(prop, str(u_el.get(prop)))
                elif prop in u_eff and prop in INHERITABLE_SVG_PROPS:
                    outer_g.set(prop, u_eff[prop])

            if local_tag(target) == "symbol":
                vx, vy, vw, vh = parse_viewbox(target.get("viewBox"), uw or 48.0, uh or 48.0)
                eff_w = uw if uw > 0 else vw
                eff_h = uh if uh > 0 else vh
                par = target.get("preserveAspectRatio") or "xMidYMid meet"

                # Attach viewport clipPath in `(ux, uy, eff_w, eff_h)` space so `slice` or out-of-viewBox geometry clips accurately!
                clip_id = f"sci_use_vp_clip_{clone_seq}"
                cp_el = ET.SubElement(root_defs, f"{{{SVG_NS}}}clipPath", {"id": clip_id})
                ET.SubElement(
                    cp_el,
                    f"{{{SVG_NS}}}rect",
                    {"x": f"{ux:.3f}", "y": f"{uy:.3f}", "width": f"{eff_w:.3f}", "height": f"{eff_h:.3f}"},
                )
                if u_tf != IDENTITY_AFFINE:
                    outer_g.set("transform", affine_to_svg_transform(u_tf))
                outer_g.set("clip-path", f"url(#{clip_id})")

                vp_mat = compute_viewport_matrix(vx, vy, vw, vh, ux, uy, eff_w, eff_h, par)
                inner_g = ET.SubElement(outer_g, f"{{{SVG_NS}}}g")
                vp_tf_str = affine_to_svg_transform(vp_mat)
                if vp_tf_str:
                    inner_g.set("transform", vp_tf_str)

                for inh_p in INHERITABLE_SVG_PROPS:
                    if target.get(inh_p) is not None and inner_g.get(inh_p) is None:
                        inner_g.set(inh_p, str(target.get(inh_p)))
                for tch in list(target):
                    if local_tag(tch) == "defs":
                        continue
                    c_copy = copy.deepcopy(tch)
                    namespace_svg_fragment_ids(c_copy, f"uclone{clone_seq}")
                    inner_g.append(c_copy)
            else:
                comb_mat = mat_mul(u_tf, (1.0, 0.0, 0.0, 1.0, ux, uy))
                tf_str = affine_to_svg_transform(comb_mat)
                if tf_str:
                    outer_g.set("transform", tf_str)
                c_copy = copy.deepcopy(target)
                namespace_svg_fragment_ids(c_copy, f"uclone{clone_seq}")
                outer_g.append(c_copy)

            idx = list(host).index(u_el)
            host.remove(u_el)
            host.insert(idx, outer_g)
            expanded_any = True

        if not expanded_any:
            break

    # Remove `<symbol>` definitions only AFTER all expansion passes complete
    for dch in list(root_defs):
        if local_tag(dch) == "symbol":
            root_defs.remove(dch)

    if flatten_gradients_for_mupdf:
        # Resolve gradient chains (`href="#parent_grad"`) and compute stop midpoint color for MuPDF NanoSVG
        grads_by_id: dict[str, ET.Element] = {
            str(dch.get("id")): dch
            for dch in list(root_defs)
            if local_tag(dch) in {"linearGradient", "radialGradient"} and dch.get("id")
        }
        grad_mid_hex: dict[str, str] = {}
        for gid, gel in grads_by_id.items():
            stops_rgb: list[tuple[int, int, int]] = []
            cur_g: ET.Element | None = gel
            seen_g: set[str] = set()
            while cur_g is not None and str(cur_g.get("id") or "") not in seen_g:
                if cur_g.get("id"):
                    seen_g.add(str(cur_g.get("id")))
                for st in cur_g.iter():
                    if local_tag(st) == "stop":
                        sc = st.get("stop-color") or parse_inline_style(st.get("style")).get("stop-color")
                        nh = normalize_hex_color(sc)
                        if nh:
                            stops_rgb.append(hex_to_rgb(nh))
                if stops_rgb:
                    break
                g_href = (cur_g.get("href") or cur_g.get(f"{{{XLINK_NS}}}href") or cur_g.get("xlink:href") or "").lstrip("#")
                cur_g = grads_by_id.get(g_href) if g_href else None
            if stops_rgb:
                mr = sum(c[0] for c in stops_rgb) // len(stops_rgb)
                mg = sum(c[1] for c in stops_rgb) // len(stops_rgb)
                mb = sum(c[2] for c in stops_rgb) // len(stops_rgb)
                grad_mid_hex[gid] = f"#{mr:02X}{mg:02X}{mb:02X}"

        if grad_mid_hex:
            for el in root.iter():
                for attr_name in ("fill", "stroke"):
                    av = (el.get(attr_name) or "").strip()
                    gm = re.match(r"^url\(\s*['\"]?#([^)'\"\s]+)['\"]?\s*\)$", av)
                    if gm and gm.group(1) in grad_mid_hex:
                        el.set(attr_name, grad_mid_hex[gm.group(1)])

    if materialize_line_markers:
        # Insert arrowhead polygon immediately after `<line>`/`<path>` inside the SAME parent so transforms & paint order hold!
        render_parents: dict[ET.Element, ET.Element] = {ch: p for p in root.iter() for ch in list(p)}
        for el in list(root.iter()):
            tag_e = local_tag(el)
            me_attr = (el.get("marker-end") or "").strip()
            ms_attr = (el.get("marker-start") or "").strip()
            has_end = bool(me_attr) and me_attr.lower() != "none"
            has_start = bool(ms_attr) and ms_attr.lower() != "none"
            if tag_e not in {"line", "path", "polyline"} or not (has_end or has_start):
                continue
            host_p = render_parents.get(el)
            if host_p is None:
                continue
            ep_local = connector_endpoints_and_tangents_world(el, IDENTITY_AFFINE)
            if ep_local is None:
                continue
            p1, p2, s_dir, e_dir = ep_local
            sc = el.get("stroke") or "#1F4E79"
            insert_pos = list(host_p).index(el) + 1
            if has_end:
                bx, by = p2[0] - e_dir[0] * 8.5, p2[1] - e_dir[1] * 8.5
                px, py = -e_dir[1] * 4.4, e_dir[0] * 4.4
                if tag_e == "line":
                    el.set("x2", f"{bx + e_dir[0] * 1.5:.2f}")
                    el.set("y2", f"{by + e_dir[1] * 1.5:.2f}")
                el.attrib.pop("marker-end", None)
                poly_end = ET.Element(
                    f"{{{SVG_NS}}}polygon",
                    {"points": f"{p2[0]:.2f},{p2[1]:.2f} {bx + px:.2f},{by + py:.2f} {bx - px:.2f},{by - py:.2f}", "fill": sc},
                )
                if el.get("transform"):
                    poly_end.set("transform", str(el.get("transform")))
                host_p.insert(insert_pos, poly_end)
                insert_pos += 1
            if has_start:
                bx, by = p1[0] + s_dir[0] * 8.5, p1[1] + s_dir[1] * 8.5
                px, py = -s_dir[1] * 4.4, s_dir[0] * 4.4
                if tag_e == "line":
                    el.set("x1", f"{bx - s_dir[0] * 1.5:.2f}")
                    el.set("y1", f"{by - s_dir[1] * 1.5:.2f}")
                el.attrib.pop("marker-start", None)
                poly_st = ET.Element(
                    f"{{{SVG_NS}}}polygon",
                    {"points": f"{p1[0]:.2f},{p1[1]:.2f} {bx + px:.2f},{by + py:.2f} {bx - px:.2f},{by - py:.2f}", "fill": sc},
                )
                if el.get("transform"):
                    poly_st.set("transform", str(el.get("transform")))
                host_p.insert(insert_pos, poly_st)

    # Materialize `stroke-dasharray` on open `<line>`/`<polyline>`/`<path>` for MuPDF NanoSVG (which ignores `stroke-dasharray`)
    for el in list(root.iter()):
        tag_d = local_tag(el)
        if tag_d not in {"line", "polyline", "path"}:
            continue
        da_raw = (el.get("stroke-dasharray") or parse_inline_style(el.get("style")).get("stroke-dasharray") or "").strip()
        if not da_raw or da_raw.lower() == "none":
            continue
        if (el.get("fill") or "none").strip().lower() not in {"none", "transparent"} and tag_d == "path":
            continue
        dash_nums = [max(1.0, float(x)) for x in re.findall(r"[0-9]*\.?[0-9]+", da_raw)]
        if not dash_nums:
            continue
        if len(dash_nums) % 2 == 1:
            dash_nums = dash_nums * 2
        pts_d: list[tuple[float, float]] = []
        if tag_d == "line":
            pts_d = [
                (parse_numeric_px(el.get("x1"), 0.0), parse_numeric_px(el.get("y1"), 0.0)),
                (parse_numeric_px(el.get("x2"), 0.0), parse_numeric_px(el.get("y2"), 0.0)),
            ]
        elif tag_d == "polyline":
            coords = [float(v) for v in re.findall(r"[-+]?(?:[0-9]*\.[0-9]+|[0-9]+)", el.get("points") or "")]
            pts_d = [(coords[i], coords[i + 1]) for i in range(0, len(coords) - 1, 2)]
        else:
            sampled_pts, is_closed_p = sample_path_points(el.get("d") or "")
            if not is_closed_p:
                pts_d = sampled_pts
        if len(pts_d) < 2:
            continue
        d_cmds: list[str] = []
        pat_idx = 0
        pat_rem = dash_nums[0]
        pen_on = True
        for k in range(len(pts_d) - 1):
            ax, ay = pts_d[k]
            bx, by = pts_d[k + 1]
            seg_l = math.hypot(bx - ax, by - ay)
            if seg_l < 1e-4:
                continue
            ux_d, uy_d = (bx - ax) / seg_l, (by - ay) / seg_l
            cur_d = 0.0
            while cur_d < seg_l - 1e-4:
                step = min(pat_rem, seg_l - cur_d)
                if pen_on:
                    sx_d, sy_d = ax + ux_d * cur_d, ay + uy_d * cur_d
                    ex_d, ey_d = ax + ux_d * (cur_d + step), ay + uy_d * (cur_d + step)
                    d_cmds.append(f"M {sx_d:.2f} {sy_d:.2f} L {ex_d:.2f} {ey_d:.2f}")
                cur_d += step
                pat_rem -= step
                if pat_rem <= 1e-4:
                    pat_idx = (pat_idx + 1) % len(dash_nums)
                    pat_rem = dash_nums[pat_idx]
                    pen_on = (pat_idx % 2 == 0)
        if d_cmds:
            el.tag = f"{{{SVG_NS}}}path"
            for drop_k in ("x1", "y1", "x2", "y2", "points", "stroke-dasharray"):
                el.attrib.pop(drop_k, None)
            el.set("fill", "none")
            el.set("d", " ".join(d_cmds))

    if normalize_centered_tspans:
        for te in root.iter():
            if local_tag(te) != "text":
                continue
            tspans = [sub for sub in te.iter() if sub is not te and local_tag(sub) == "tspan"]
            if len(tspans) >= 1 and (te.get("text-anchor") or "").strip().lower() == "middle" and all(s.get("x") is None for s in tspans):
                cur_fs = parse_numeric_px(te.get("font-size"), 12.5)
                fw = str(te.get("font-weight") or "400")
                is_b = fw in {"bold", "700", "800"}
                tot_w = measure_text_px(te.text or "", cur_fs, bold=is_b)
                for sp in list(te):
                    if local_tag(sp) == "tspan":
                        s_fs = parse_numeric_px(sp.get("font-size"), cur_fs, container_px=cur_fs, font_px=cur_fs)
                        tot_w += measure_text_px("".join(sp.itertext()), s_fs, bold=is_b)
                        tot_w += measure_text_px(sp.tail or "", cur_fs, bold=is_b)
                mid_x = parse_numeric_px(te.get("x"), 0.0)
                te.set("x", f"{mid_x - tot_w * 0.5:.2f}")
                te.set("text-anchor", "start")

    out_xml = ET.tostring(root, encoding="unicode")
    if "xmlns:xlink=" not in out_xml:
        out_xml = out_xml.replace("<svg ", f'<svg xmlns:xlink="{XLINK_NS}" ', 1)
    return out_xml


def _load_pillow_font(px_size: int, has_cjk: bool = False) -> Any:
    fnt = load_measurement_font(max(9, px_size), has_cjk=has_cjk)
    if fnt is not None:
        return fnt
    from PIL import ImageFont

    return ImageFont.load_default()


def _render_svg_pillow_fallback(
    expanded_svg_xml: str,
    png_path: Path,
    target_w: int | None = None,
    target_h: int | None = None,
    dpi: int = 300,
    scale: float | None = None,
) -> dict[str, Any]:
    """Pure-Pillow vector fallback supporting `<tspan>` per-run sizes/dy, dashed strokes, rotated primitives, arcs, and `<image>`."""
    from PIL import Image, ImageDraw

    root = ET.fromstring(expanded_svg_xml)
    cascaded, parent_map = compute_cascaded_styles(root)
    gradient_colors: dict[str, str] = {}
    for el in root.iter():
        if local_tag(el) in {"linearGradient", "radialGradient"} and el.get("id"):
            stops: list[tuple[int, int, int]] = []
            for st in el.iter():
                if local_tag(st) == "stop":
                    sc = st.get("stop-color") or parse_inline_style(st.get("style")).get("stop-color")
                    nh = normalize_hex_color(sc)
                    if nh:
                        stops.append(hex_to_rgb(nh))
            if stops:
                gradient_colors[str(el.get("id"))] = (
                    f"#{sum(c[0] for c in stops)//len(stops):02X}"
                    f"{sum(c[1] for c in stops)//len(stops):02X}"
                    f"{sum(c[2] for c in stops)//len(stops):02X}"
                )

    def _resolve_color_or_grad(raw_val: Any) -> str | None:
        nh = normalize_hex_color(raw_val)
        if nh:
            return nh
        if isinstance(raw_val, str):
            m = re.match(r"^url\(\s*['\"]?#([^)'\"\s]+)['\"]?\s*\)$", raw_val.strip())
            if m and m.group(1) in gradient_colors:
                return gradient_colors[m.group(1)]
        return None

    vx, vy, vw, vh = parse_viewbox(
        root.get("viewBox"),
        parse_numeric_px(root.get("width"), 800.0),
        parse_numeric_px(root.get("height"), 400.0),
    )
    eff_scale = scale if scale is not None else (dpi / 96.0)
    w = max(160, int(target_w if target_w is not None else round(vw * eff_scale)))
    h = max(100, int(target_h if target_h is not None else round(vh * eff_scale)))
    sx = w / max(1.0, vw)
    sy = h / max(1.0, vh)
    draw_scale = min(sx, sy)

    im = Image.new("RGBA", (w, h), (255, 255, 255, 255))
    draw = ImageDraw.Draw(im)
    base_mat: Affine2D = (draw_scale, 0.0, 0.0, draw_scale, -vx * draw_scale, -vy * draw_scale)
    font_cache: dict[tuple[int, bool], Any] = {}

    def _get_font(sz: float, has_cjk: bool = False) -> Any:
        isz = max(9, int(round(sz)))
        key = (isz, has_cjk)
        if key not in font_cache:
            font_cache[key] = _load_pillow_font(isz, has_cjk=has_cjk)
        return font_cache[key]

    def _draw_polyline_with_dash(pts: list[tuple[float, float]], color_rgb: tuple[int, int, int], width: int, dash_str: str | None) -> None:
        if len(pts) < 2:
            return
        if not dash_str or dash_str.strip().lower() == "none":
            draw.line(pts, fill=color_rgb, width=width)
            return
        d_nums = [max(2.0, v * draw_scale) for v in parse_number_list(dash_str)]
        if not d_nums:
            draw.line(pts, fill=color_rgb, width=width)
            return
        on_len, off_len = d_nums[0], (d_nums[1] if len(d_nums) > 1 else d_nums[0])
        for p_a, p_b in zip(pts[:-1], pts[1:]):
            seg_len = math.hypot(p_b[0] - p_a[0], p_b[1] - p_a[1])
            if seg_len < 1e-3:
                continue
            ux, uy = (p_b[0] - p_a[0]) / seg_len, (p_b[1] - p_a[1]) / seg_len
            dist = 0.0
            while dist < seg_len:
                d_end = min(seg_len, dist + on_len)
                draw.line([(p_a[0] + ux * dist, p_a[1] + uy * dist), (p_a[0] + ux * d_end, p_a[1] + uy * d_end)], fill=color_rgb, width=width)
                dist += on_len + off_len

    def _walk_draw(node: ET.Element, cur_mat: Affine2D) -> None:
        if is_element_effectively_hidden(node, cascaded, parent_map):
            return
        tag = local_tag(node)
        eff = cascaded.get(node, {})
        nmat = mat_mul(cur_mat, parse_transform_matrix(node.get("transform")))
        if tag == "svg" and node is not root:
            nx = parse_numeric_px(node.get("x"), 0.0)
            ny = parse_numeric_px(node.get("y"), 0.0)
            nw = parse_numeric_px(node.get("width"), vw)
            nh_v = parse_numeric_px(node.get("height"), vh)
            if node.get("viewBox"):
                svx, svy, svw, svh = parse_viewbox(node.get("viewBox"), nw, nh_v)
                nmat = mat_mul(nmat, compute_viewport_matrix(svx, svy, svw, svh, nx, ny, nw, nh_v, node.get("preserveAspectRatio")))
            elif nx != 0 or ny != 0:
                nmat = mat_mul(nmat, (1.0, 0.0, 0.0, 1.0, nx, ny))

        approx_scale = max(0.2, math.hypot(nmat[0], nmat[1]))
        fill_c = _resolve_color_or_grad(eff.get("fill"))
        stroke_c = _resolve_color_or_grad(eff.get("stroke"))
        sw = max(1, int(round(parse_numeric_px(eff.get("stroke-width"), 1.5) * approx_scale)))
        dash_s = eff.get("stroke-dasharray")
        has_rot = abs(nmat[1]) > 1e-4 or abs(nmat[2]) > 1e-4

        if tag == "rect":
            rx0 = parse_numeric_px(node.get("x"), 0.0)
            ry0 = parse_numeric_px(node.get("y"), 0.0)
            rw = parse_numeric_px(node.get("width"), 0.0)
            rh = parse_numeric_px(node.get("height"), 0.0)
            if has_rot:
                corners = [apply_mat(nmat, cx, cy) for cx, cy in ((rx0, ry0), (rx0 + rw, ry0), (rx0 + rw, ry0 + rh), (rx0, ry0 + rh))]
                if fill_c:
                    draw.polygon(corners, fill=hex_to_rgb(fill_c))
                if stroke_c:
                    _draw_polyline_with_dash(corners + [corners[0]], hex_to_rgb(stroke_c), sw, dash_s)
            else:
                p0 = apply_mat(nmat, rx0, ry0)
                p1 = apply_mat(nmat, rx0 + rw, ry0 + rh)
                x0, x1 = sorted((p0[0], p1[0]))
                y0, y1 = sorted((p0[1], p1[1]))
                rad = int(round(parse_numeric_px(eff.get("rx"), 0.0) * approx_scale))
                draw.rounded_rectangle(
                    [x0, y0, max(x0 + 1, x1), max(y0 + 1, y1)],
                    radius=max(0, rad),
                    fill=hex_to_rgb(fill_c) if fill_c else None,
                    outline=hex_to_rgb(stroke_c) if stroke_c else None,
                    width=sw,
                )
        elif tag in {"circle", "ellipse"}:
            cx = parse_numeric_px(node.get("cx"), 0.0)
            cy = parse_numeric_px(node.get("cy"), 0.0)
            rx = parse_numeric_px(node.get("r") if tag == "circle" else node.get("rx"), 0.0)
            ry = rx if tag == "circle" else parse_numeric_px(node.get("ry"), 0.0)
            pts_e = [apply_mat(nmat, cx + rx * math.cos(2 * math.pi * k / 28), cy + ry * math.sin(2 * math.pi * k / 28)) for k in range(28)]
            if fill_c:
                draw.polygon(pts_e, fill=hex_to_rgb(fill_c))
            if stroke_c:
                _draw_polyline_with_dash(pts_e + [pts_e[0]], hex_to_rgb(stroke_c), sw, dash_s)
        elif tag == "polygon":
            nums = parse_number_list(node.get("points"))
            if len(nums) >= 6:
                pts = [apply_mat(nmat, nums[k], nums[k + 1]) for k in range(0, len(nums) - 1, 2)]
                if fill_c:
                    draw.polygon(pts, fill=hex_to_rgb(fill_c))
                if stroke_c:
                    _draw_polyline_with_dash(pts + [pts[0]], hex_to_rgb(stroke_c), sw, dash_s)
        elif tag == "polyline":
            nums = parse_number_list(node.get("points"))
            if len(nums) >= 4 and stroke_c:
                pts = [apply_mat(nmat, nums[k], nums[k + 1]) for k in range(0, len(nums) - 1, 2)]
                _draw_polyline_with_dash(pts, hex_to_rgb(stroke_c), sw, dash_s)
        elif tag == "line":
            if stroke_c:
                p1 = apply_mat(nmat, parse_numeric_px(node.get("x1"), 0.0), parse_numeric_px(node.get("y1"), 0.0))
                p2 = apply_mat(nmat, parse_numeric_px(node.get("x2"), 0.0), parse_numeric_px(node.get("y2"), 0.0))
                _draw_polyline_with_dash([p1, p2], hex_to_rgb(stroke_c), sw, dash_s)
        elif tag == "path":
            raw_pts, is_closed = sample_path_points(node.get("d") or "")
            if len(raw_pts) >= 2:
                pts = [apply_mat(nmat, px, py) for px, py in raw_pts]
                if is_closed and fill_c and len(pts) >= 3:
                    draw.polygon(pts, fill=hex_to_rgb(fill_c))
                if stroke_c:
                    _draw_polyline_with_dash(pts + ([pts[0]] if is_closed else []), hex_to_rgb(stroke_c), sw, dash_s)
        elif tag == "image":
            href = node.get("href") or node.get(f"{{{XLINK_NS}}}href") or node.get("xlink:href") or ""
            if href.startswith("data:image/") and ";base64," in href:
                try:
                    b64_part = href.split(";base64,", 1)[1]
                    sub_im = Image.open(io.BytesIO(base64.b64decode(b64_part))).convert("RGBA")
                    ix = parse_numeric_px(node.get("x"), 0.0)
                    iy = parse_numeric_px(node.get("y"), 0.0)
                    iw = parse_numeric_px(node.get("width"), float(sub_im.width))
                    ih = parse_numeric_px(node.get("height"), float(sub_im.height))
                    p0 = apply_mat(nmat, ix, iy)
                    p1 = apply_mat(nmat, ix + iw, iy + ih)
                    tx0, tx1 = sorted((int(round(p0[0])), int(round(p1[0]))))
                    ty0, ty1 = sorted((int(round(p0[1])), int(round(p1[1]))))
                    if tx1 > tx0 and ty1 > ty0:
                        resized = sub_im.resize((tx1 - tx0, ty1 - ty0))
                        im.alpha_composite(resized, (max(0, tx0), max(0, ty0)))
                except Exception:
                    pass
        elif tag == "text":
            # Render `<text>` + `<tspan>` runs honoring per-run `font-size`, `dy`, `dx`, and `fill`!
            base_fs_user = parse_numeric_px(eff.get("font-size"), 12.5)
            runs: list[tuple[str, float, float, str]] = []  # (text_chunk, fs_px_scaled, cum_dy_scaled, color_hex)
            cur_dy_user = 0.0

            if node.text:
                runs.append((node.text, base_fs_user * approx_scale, 0.0, fill_c or "#0F172A"))
            for sp in list(node):
                if local_tag(sp) != "tspan":
                    continue
                sp_eff = cascaded.get(sp, {})
                sp_fs_user = parse_numeric_px(sp.get("font-size") or sp_eff.get("font-size"), base_fs_user, container_px=base_fs_user, font_px=base_fs_user)
                if sp.get("y") is not None:
                    cur_dy_user = 0.0
                if sp.get("dy") is not None:
                    cur_dy_user += parse_numeric_px(sp.get("dy"), 0.0, container_px=base_fs_user, font_px=base_fs_user)
                bsh = (sp.get("baseline-shift") or sp_eff.get("baseline-shift") or "").strip().lower()
                extra_bsh = (0.28 * base_fs_user) if bsh == "sub" else ((-0.35 * base_fs_user) if bsh == "super" else 0.0)
                sp_txt = "".join(sp.itertext())
                sp_col = _resolve_color_or_grad(sp_eff.get("fill")) or fill_c or "#0F172A"
                if sp_txt:
                    runs.append((sp_txt, sp_fs_user * approx_scale, (cur_dy_user + extra_bsh) * approx_scale, sp_col))
                if sp.tail:
                    runs.append((sp.tail, base_fs_user * approx_scale, cur_dy_user * approx_scale, fill_c or "#0F172A"))

            if runs:
                tx, ty = apply_mat(nmat, parse_numeric_px(node.get("x"), 0.0), parse_numeric_px(node.get("y"), 0.0))
                anchor = (node.get("text-anchor") or eff.get("text-anchor") or "start").strip().lower()
                run_fonts_widths: list[tuple[Any, float]] = []
                tot_w = 0.0
                for r_txt, r_fs, _, _ in runs:
                    has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in r_txt)
                    fnt = _get_font(r_fs, has_cjk=has_cjk)
                    try:
                        rw = float(fnt.getlength(r_txt))
                    except Exception:
                        tb = draw.textbbox((0, 0), r_txt, font=fnt)
                        rw = float(tb[2] - tb[0])
                    run_fonts_widths.append((fnt, rw))
                    tot_w += rw
                if anchor == "middle":
                    tx -= tot_w * 0.5
                elif anchor == "end":
                    tx -= tot_w
                cur_x = tx
                for (r_txt, r_fs, r_dy, r_col), (fnt, rw) in zip(runs, run_fonts_widths):
                    draw.text((cur_x, ty - r_fs * 0.85 + r_dy), r_txt, fill=hex_to_rgb(r_col), font=fnt)
                    cur_x += rw
            return

        for ch in list(node):
            _walk_draw(ch, nmat)

    _walk_draw(root, base_mat)
    png_path.parent.mkdir(parents=True, exist_ok=True)
    im.convert("RGB").save(png_path, format="PNG", dpi=(dpi, dpi))
    return {"renderer": "pillow_truetype_vector", "width": w, "height": h, "dpi": dpi, "path": str(png_path)}


def _verify_rendered_png_fidelity(
    cand_png: Path,
    expected_w: int,
    expected_h: int,
    dpi: int,
    svg_vb: tuple[float, float, float, float],
    required_world_bboxes: list[tuple[float, float, float, float]],
    bg_rgb: tuple[int, int, int],
) -> dict[str, Any] | None:
    """Verify format=='PNG', dimensions, non-blankness, AND non-empty ink inside expected world slot/node regions!"""
    if not cand_png.is_file() or cand_png.stat().st_size <= 100:
        return None
    try:
        from PIL import Image, ImageStat

        with Image.open(cand_png) as im:
            im.load()
            if im.format != "PNG" or im.width < 64 or im.height < 48:
                return None
            rgb = im.convert("RGB")
            stat = ImageStat.Stat(rgb)
            max_std = max(stat.stddev) if stat.stddev else 0.0
            if max_std <= 1.2:
                return None

            vx, vy, vw, vh = svg_vb
            sx = rgb.width / max(1.0, vw)
            sy = rgb.height / max(1.0, vh)
            empty_regions = 0
            for (wx0, wy0, wx1, wy1) in required_world_bboxes:
                px0 = max(0, int(math.floor((wx0 - vx) * sx)))
                py0 = max(0, int(math.floor((wy0 - vy) * sy)))
                px1 = min(rgb.width, int(math.ceil((wx1 - vx) * sx)))
                py1 = min(rgb.height, int(math.ceil((wy1 - vy) * sy)))
                if px1 - px0 < 3 or py1 - py0 < 3:
                    continue
                crop_b = rgb.crop((px0, py0, px1, py1)).tobytes()
                has_fg = any(
                    (abs(crop_b[i] - bg_rgb[0]) + abs(crop_b[i + 1] - bg_rgb[1]) + abs(crop_b[i + 2] - bg_rgb[2])) > 26
                    for i in range(0, len(crop_b), 3)
                )
                if not has_fg:
                    empty_regions += 1
            if required_world_bboxes and empty_regions > 0:
                return None

            return {"width": rgb.width, "height": rgb.height, "dpi": dpi, "max_stddev": round(max_std, 2)}
    except Exception:
        return None


def render_svg_to_png(
    svg_xml: str,
    png_path: Path,
    dpi: int = 300,
    required_world_bboxes: list[tuple[float, float, float, float]] | None = None,
) -> dict[str, Any]:
    """Capable-backend-first SVG->PNG renderer with per-backend compatibility gating, region coverage verification,
    per-attempt temp cleanup, and atomic `os.replace` publishing.
    """
    png_path.parent.mkdir(parents=True, exist_ok=True)
    root = ET.fromstring(svg_xml)
    decl_w = parse_numeric_px(root.get("width"), 0.0)
    decl_h = parse_numeric_px(root.get("height"), 0.0)
    vx, vy, vw, vh = parse_viewbox(root.get("viewBox"), decl_w or 800.0, decl_h or 400.0)
    css_w = decl_w if decl_w > 0 else vw
    css_h = decl_h if decl_h > 0 else vh
    target_w = max(160, int(round(css_w * dpi / 96.0)))
    target_h = max(100, int(round(css_h * dpi / 96.0)))

    bg_rgb = (255, 255, 255)
    for ch in list(root):
        if local_tag(ch) == "rect" and "sci-canvas-bg" in (ch.get("class") or ""):
            nh = normalize_hex_color(ch.get("fill"))
            if nh:
                bg_rgb = hex_to_rgb(nh)
            break

    # Auto-discover visible `<use>` slot world bboxes if caller didn't supply explicit `required_world_bboxes`
    req_bbs = list(required_world_bboxes or [])
    if not req_bbs:
        cascaded_r, pmap_r = compute_cascaded_styles(root)
        bbs_r, _, _ = compute_world_geometry(root, cascaded_r)
        for el in root.iter():
            if local_tag(el) == "use" and not is_element_effectively_hidden(el, cascaded_r, pmap_r) and el in bbs_r:
                ub = bbs_r[el]
                if ub[0] >= vx and ub[1] >= vy and ub[2] <= vx + vw and ub[3] <= vy + vh:
                    req_bbs.append(ub)

    def _publish_verified(cand_file: Path, backend_name: str) -> dict[str, Any] | None:
        v = _verify_rendered_png_fidelity(cand_file, target_w, target_h, dpi, (vx, vy, vw, vh), req_bbs, bg_rgb)
        if not v:
            return None
        # Ensure consistent DPI metadata and atomic publish
        try:
            from PIL import Image

            with Image.open(cand_file) as im:
                rgb_out = im.convert("RGB")
                rgb_out.save(cand_file, format="PNG", dpi=(dpi, dpi))
        except Exception:
            pass
        os.replace(cand_file, png_path)
        return {"renderer": backend_name, **v, "path": str(png_path)}

    orig_bytes = svg_xml.encode("utf-8")

    # Tier 1 (Capable Native SVG 1.1/2 Backends on UNMODIFIED original SVG first!): CairoSVG -> rsvg-convert -> Inkscape
    tmp_cand = png_path.parent / f".tmp_png_{uuid.uuid4().hex[:10]}.png"
    tmp_svg = png_path.parent / f".tmp_svg_{uuid.uuid4().hex[:10]}.svg"
    try:
        try:
            import cairosvg  # type: ignore

            cairosvg.svg2png(bytestring=orig_bytes, write_to=str(tmp_cand), output_width=target_w, output_height=target_h, dpi=dpi)
            ok = _publish_verified(tmp_cand, "cairosvg_native")
            if ok:
                return ok
        except Exception:
            pass

        if shutil.which("rsvg-convert"):
            try:
                tmp_svg.write_bytes(orig_bytes)
                subprocess.run(
                    ["rsvg-convert", "-w", str(target_w), "-h", str(target_h), "-d", str(dpi), "-p", str(dpi), "-f", "png", "-o", str(tmp_cand), str(tmp_svg)],
                    check=True,
                    capture_output=True,
                    timeout=30,
                )
                ok = _publish_verified(tmp_cand, "rsvg-convert_native")
                if ok:
                    return ok
            except Exception:
                pass

        if shutil.which("inkscape"):
            try:
                tmp_svg.write_bytes(orig_bytes)
                subprocess.run(
                    ["inkscape", str(tmp_svg), "--export-type=png", f"--export-filename={tmp_cand}", f"-w={target_w}", f"-h={target_h}"],
                    check=True,
                    capture_output=True,
                    timeout=45,
                )
                ok = _publish_verified(tmp_cand, "inkscape_native")
                if ok:
                    return ok
            except Exception:
                pass

        # Tier 2: PyMuPDF (`pymupdf`/`fitz`) — try original SVG first if no `<use>`/`url(#grad)`, else gated NanoSVG-safe clone!
        try:
            try:
                import pymupdf as _mupdf  # type: ignore
            except ImportError:
                import fitz as _mupdf  # type: ignore

            has_use_or_grad = ("<use" in svg_xml) or ("linearGradient" in svg_xml) or ("radialGradient" in svg_xml) or ("marker-" in svg_xml) or ("<tspan" in svg_xml)
            if not has_use_or_grad:
                doc0 = _mupdf.open(stream=orig_bytes, filetype="svg")
                zoom0 = target_w / max(1.0, doc0[0].rect.width)
                pix0 = doc0[0].get_pixmap(matrix=_mupdf.Matrix(zoom0, zoom0), alpha=False)
                pix0.save(str(tmp_cand))
                doc0.close()
                ok = _publish_verified(tmp_cand, "pymupdf_native")
                if ok:
                    return ok

            mupdf_xml = prepare_svg_for_rasterization(
                svg_xml,
                flatten_gradients_for_mupdf=True,
                materialize_line_markers=True,
                normalize_centered_tspans=True,
            )
            doc = _mupdf.open(stream=mupdf_xml.encode("utf-8"), filetype="svg")
            zoom = target_w / max(1.0, doc[0].rect.width)
            pix = doc[0].get_pixmap(matrix=_mupdf.Matrix(zoom, zoom), alpha=False)
            pix.save(str(tmp_cand))
            doc.close()
            ok = _publish_verified(tmp_cand, "pymupdf_gated")
            if ok:
                return ok
        except Exception:
            pass

        # Tier 3: Limited TrueType Pillow Vector Fallback on `<use>`-expanded SVG
        pil_xml = prepare_svg_for_rasterization(
            svg_xml,
            flatten_gradients_for_mupdf=False,
            materialize_line_markers=True,
            normalize_centered_tspans=False,
        )
        _render_svg_pillow_fallback(pil_xml, tmp_cand, target_w=target_w, target_h=target_h, dpi=dpi)
        if tmp_cand.is_file():
            os.replace(tmp_cand, png_path)
        return {"renderer": "pillow_truetype_vector", "width": target_w, "height": target_h, "dpi": dpi, "degraded_fallback": True, "path": str(png_path)}
    finally:
        for tf in (tmp_cand, tmp_svg):
            if tf.exists():
                try:
                    tf.unlink()
                except OSError:
                    pass


# ---------------------------------------------------------------------------
# 5. Publication-Size Contact Sheet Generator (`render_series_contact_sheet`)
# ---------------------------------------------------------------------------


def render_series_contact_sheet(
    panel_entries: list[dict[str, Any]],
    contact_sheet_path: Path,
    max_thumb_w: int = 560,
    max_thumb_h: int = 360,
) -> dict[str, Any] | None:
    """Render one publication-scale multi-panel contact sheet PNG in `/app/work/contact_sheet.png`."""
    try:
        from PIL import Image, ImageDraw
    except Exception:
        return None

    thumbs: list[tuple[str, Any]] = []
    for entry in panel_entries:
        fid = str(entry.get("figure_id") or "panel")
        p_str = entry.get("png_path") or entry.get("output_png") or entry.get("source_raster")
        if p_str and Path(str(p_str)).is_file():
            try:
                with Image.open(str(p_str)) as im:
                    cp = im.convert("RGB")
                    cp.thumbnail((max_thumb_w, max_thumb_h))
                    thumbs.append((f"{fid} [{entry.get('action', '')}]", cp))
                    continue
            except Exception:
                pass
        s_str = entry.get("svg_path") or entry.get("output_svg") or entry.get("source_svg")
        if s_str and Path(str(s_str)).is_file():
            tmp_t = contact_sheet_path.parent / f".tmp_cs_{slugify_id(fid)}.png"
            try:
                render_svg_to_png(Path(str(s_str)).read_text(encoding="utf-8", errors="replace"), tmp_t, dpi=144)
                if tmp_t.is_file():
                    with Image.open(tmp_t) as im:
                        cp = im.convert("RGB")
                        cp.thumbnail((max_thumb_w, max_thumb_h))
                        thumbs.append((f"{fid} [{entry.get('action', '')}]", cp))
            except Exception:
                pass
            finally:
                if tmp_t.exists():
                    try:
                        tmp_t.unlink()
                    except OSError:
                        pass

    if not thumbs:
        return None

    cols = min(2, len(thumbs))
    rows = math.ceil(len(thumbs) / cols)
    pad = 20
    hdr_h = 28
    cell_w = max(t[1].width for t in thumbs) + 16
    cell_h = max(t[1].height for t in thumbs) + hdr_h + 16
    sheet_w = pad * 2 + cols * cell_w + max(0, cols - 1) * pad
    sheet_h = pad * 2 + rows * cell_h + max(0, rows - 1) * pad

    sheet = Image.new("RGB", (sheet_w, sheet_h), (241, 245, 249))
    draw = ImageDraw.Draw(sheet)
    fnt = _load_pillow_font(14, has_cjk=False)

    for idx, (caption, tim) in enumerate(thumbs):
        r, c = idx // cols, idx % cols
        cx = pad + c * (cell_w + pad)
        cy = pad + r * (cell_h + pad)
        draw.rounded_rectangle([cx, cy, cx + cell_w, cy + cell_h], radius=8, fill=(255, 255, 255), outline=(148, 163, 184), width=2)
        draw.text((cx + 10, cy + 6), caption[:64], fill=(15, 23, 42), font=fnt)
        ix = cx + (cell_w - tim.width) // 2
        iy = cy + hdr_h + (cell_h - hdr_h - tim.height) // 2
        sheet.paste(tim, (ix, iy))

    contact_sheet_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(contact_sheet_path, format="PNG")
    return {"path": str(contact_sheet_path), "panels": len(thumbs), "width": sheet_w, "height": sheet_h}


# ---------------------------------------------------------------------------
# 6. Staged Atomic Build Executor (`execute_series_build`)
# ---------------------------------------------------------------------------


def _atomic_write_text(target_path: Path, content: str) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_art_", suffix=target_path.suffix, dir=str(target_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target_path)
    except Exception:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise


def _write_config_json_or_yaml(target_path: Path, payload: dict[str, Any]) -> None:
    if target_path.suffix.lower() in {".yaml", ".yml"}:
        try:
            import yaml  # type: ignore

            text = yaml.safe_dump(payload, allow_unicode=True, sort_keys=False)
        except Exception:
            text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        _atomic_write_text(target_path, text)
    else:
        atomic_write_json(target_path, payload)


def execute_series_build(
    plan_path: Path,
    output_dir: Path,
    work_dir: Path | None = None,
    invoke_image_tool: bool = False,
    native_candidates_path: Path | None = None,
    image_wall_budget_sec: float = 90.0,
) -> dict[str, Any]:
    """Preflight writable paths, execute & verify declared image jobs BEFORE composition, build into a staging
    directory, render faithful PNG previews, and atomically publish all deliverables so a failed rebuild never
    leaves `output_dir` in a half-replaced inconsistent state!
    """
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    wdir = work_dir or plan_path.parent
    wdir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    style_cfg = plan["style_config"]
    asset_catalog = load_full_asset_catalog_for_plan(plan, plan_path.parent)
    global_rules = plan.get("global_label_to_asset_rules") or {}
    figures: list[dict[str, Any]] = plan.get("figures", [])
    if not figures:
        raise ValueError("Series plan contains zero figures.")

    resolved_out_root = output_dir.resolve()
    reserved_result = resolved_out_root / "result.json"

    def _resolve_out_path(rel_or_abs: str, role_label: str) -> Path:
        p = Path(rel_or_abs)
        cand = p.resolve() if p.is_absolute() else (resolved_out_root / p).resolve()
        if not (cand == resolved_out_root or resolved_out_root in cand.parents):
            raise ValueError(f"{role_label} path escapes output_dir ({output_dir}): {rel_or_abs}")
        if cand == reserved_result:
            raise ValueError(f"{role_label} path must not overwrite reserved result.json: {rel_or_abs}")
        return cand

    # 1. Preflight ALL explicit AND derived PNG paths before writing a single byte!
    seen_fids: set[str] = set()
    claimed_paths: dict[Path, str] = {}
    style_out_path = _resolve_out_path(plan.get("style_config_output") or "style_config.json", "style_config")
    mapping_out_path = _resolve_out_path(plan.get("asset_mapping_output") or "asset_stage_mapping.json", "asset_mapping")
    if style_out_path == mapping_out_path:
        raise ValueError(f"style_config and asset_mapping resolve to identical path: {style_out_path}")
    claimed_paths[style_out_path] = "style_config_output"
    claimed_paths[mapping_out_path] = "asset_mapping_output"

    figure_target_paths: list[tuple[Path | None, Path | None]] = []
    for fp in figures:
        fid = str(fp.get("figure_id") or "")
        if not fid or fid in seen_fids:
            raise ValueError(f"Duplicate or empty figure_id in series_plan.json: {fid!r}")
        seen_fids.add(fid)
        act = fp.get("action", "synthesize_new")
        sp: Path | None = None
        if act != "pure_png":
            sp = _resolve_out_path(fp["output_svg"], f"{fid}.output_svg")
            if sp in claimed_paths:
                raise ValueError(f"Output path collision on {sp} (between {fid}.output_svg and {claimed_paths[sp]})")
            claimed_paths[sp] = f"{fid}.output_svg"
        pp: Path | None = None
        if fp.get("render_png", True) or act == "pure_png":
            pp = _resolve_out_path(fp["output_png"], f"{fid}.output_png") if fp.get("output_png") else (sp.with_suffix(".png") if sp else _resolve_out_path(f"figures/{slugify_id(fid)}.png", f"{fid}.output_png"))
            if pp in claimed_paths:
                raise ValueError(f"Output path collision on {pp} (between {fid}.output_png and {claimed_paths[pp]})")
            claimed_paths[pp] = f"{fid}.output_png"
        figure_target_paths.append((sp, pp))

    # 2. Load frozen evidence + resources manifest and run Image-Gen/Edit Orchestration BEFORE composition!
    ev_path = wdir / str(plan.get("frozen_evidence_ref") or "frozen_source_evidence.json")
    frozen_ev = json.loads(ev_path.read_text(encoding="utf-8")) if ev_path.is_file() else {}
    res_manifest = load_resources_manifest([wdir, output_dir, plan_path.parent])
    old_ig_path = wdir / "image_gen_plan.json"
    if old_ig_path.is_file() and not res_manifest.get("image_gen_tools"):
        try:
            old_ig = json.loads(old_ig_path.read_text(encoding="utf-8"))
            if old_ig.get("declared_image_gen_tools"):
                res_manifest["image_gen_tools"] = old_ig["declared_image_gen_tools"]
        except Exception:
            pass

    nat_cand_file = native_candidates_path or (wdir / "native_image_candidates.json")
    has_nat_cands = nat_cand_file.is_file()
    should_run_ig = bool(invoke_image_tool or has_nat_cands or plan.get("regenerate_role_masters") or any(f.get("use_image_gen") or f.get("action") in {"hybrid_image_edit", "pure_png"} for f in figures))

    ig_report: dict[str, Any] = {"jobs_total": 0, "jobs_accepted": 0, "approved_role_masters": {}, "approved_panel_candidates": {}, "invocations": []}
    if should_run_ig:
        jobs_manifest = compile_validated_image_jobs(
            plan,
            asset_catalog,
            frozen_ev,
            res_manifest,
            wdir,
            render_svg_fn=lambda xml, dest, d: render_svg_to_png(xml, dest, dpi=d),
            invoke_requested=invoke_image_tool,
            native_candidates_present=has_nat_cands,
        )
        if jobs_manifest.get("jobs"):
            bg_rgb_pal = hex_to_rgb(style_cfg["palette"]["canvas_bg"])
            ig_report = execute_and_verify_image_jobs(
                jobs_manifest,
                asset_catalog,
                wdir,
                bg_rgb=bg_rgb_pal,
                max_wall_sec=image_wall_budget_sec,
                native_candidates_path=nat_cand_file if has_nat_cands else None,
                invoke_declared_tools=bool(invoke_image_tool or any(f.get("use_image_gen") or f.get("action") in {"hybrid_image_edit", "pure_png"} for f in figures)),
            )

    approved_panels = ig_report.get("approved_panel_candidates") or {}

    # 3. Deterministic Series Orientation Vote (from semantic node coordinates & explicit orientation, NEVER raster canvas aspect ratio!)
    detected_orientations: list[str] = []
    ev_figs = (frozen_ev.get("figures") or {}) if isinstance(frozen_ev, dict) else {}
    for fp in figures:
        if fp.get("layout_orientation") in {"horizontal", "vertical", "grid"}:
            detected_orientations.append(fp["layout_orientation"])
            continue
        fid = fp["figure_id"]
        if fid in ev_figs and ev_figs[fid].get("detected_orientation") in {"horizontal", "vertical", "grid"}:
            detected_orientations.append(ev_figs[fid]["detected_orientation"])
        elif fp.get("action") == "unify_existing":
            if not fp.get("source_svg") or not Path(fp["source_svg"]).is_file():
                raise FileNotFoundError(f"Missing source_svg for unify_existing figure '{fid}': {fp.get('source_svg')}")
            from style_and_asset_extractor import analyze_svg_structure_for_evidence

            ev_live = analyze_svg_structure_for_evidence(Path(fp["source_svg"]))
            detected_orientations.append(ev_live["detected_orientation"])

    if detected_orientations:
        # Deterministic tie-break preserving first-seen panel order (NO Python `set` iteration randomness!)
        freq: dict[str, int] = {}
        first_pos: dict[str, int] = {}
        for idx_o, o in enumerate(detected_orientations):
            freq[o] = freq.get(o, 0) + 1
            first_pos.setdefault(o, idx_o)
        series_dominant_ori = min(freq.keys(), key=lambda o: (-freq[o], first_pos[o]))
    else:
        series_dominant_ori = style_cfg["layout_rules"]["default_orientation"]

    # 4. Build all deliverables into an isolated staging directory first!
    stage_dir = wdir / f".stage_publish_{uuid.uuid4().hex[:8]}"
    stage_dir.mkdir(parents=True, exist_ok=True)
    staged_moves: list[tuple[Path, Path]] = []
    build_records: list[dict[str, Any]] = []

    def _staged_for(final_dest: Path) -> Path:
        rel = final_dest.relative_to(resolved_out_root)
        sp_loc = stage_dir / rel
        sp_loc.parent.mkdir(parents=True, exist_ok=True)
        return sp_loc

    try:
        for fp, (final_svg_path, final_png_path) in zip(figures, figure_target_paths):
            fid = fp["figure_id"]
            act = fp.get("action", "synthesize_new")
            src_svg = Path(fp["source_svg"]) if fp.get("source_svg") else None
            src_raster = Path(fp["source_raster"]) if fp.get("source_raster") else None
            ap_cand = approved_panels.get(fid)

            if act == "pure_png":
                if ap_cand and Path(ap_cand["approved_png"]).is_file():
                    src_for_png = Path(ap_cand["approved_png"])
                elif src_raster and src_raster.is_file():
                    src_for_png = src_raster
                else:
                    raise ValueError(f"pure_png figure '{fid}' has neither an approved generated PNG nor a source_raster.")
                assert final_png_path is not None
                staged_png = _staged_for(final_png_path)
                from PIL import Image
                # A JPEG/WebP source must be re-encoded, not renamed as a PNG.
                with Image.open(src_for_png) as pim:
                    png_metadata = {"dpi": pim.info["dpi"]} if "dpi" in pim.info else {}
                    pim.convert("RGBA" if "A" in pim.getbands() or "transparency" in pim.info else "RGB").save(
                        staged_png,format="PNG",**png_metadata)
                staged_moves.append((staged_png, final_png_path))
                from PIL import Image

                with Image.open(staged_png) as pim:
                    pw, ph = pim.size
                    measured_dpi = pim.info.get("dpi",(None,None))[0]
                png_info = {"renderer": "verified_pure_png", "width": pw, "height": ph, "dpi": measured_dpi, "path": str(final_png_path)}
                meta = {
                    "figure_id": fid,
                    "operation": fp.get("operation", "add"),
                    "action": "pure_png",
                    "image_gen_consumed": ap_cand is not None,
                    "approved_ai_raster": ap_cand["approved_png"] if ap_cand else None,
                    "layout_orientation": fp.get("layout_orientation") or series_dominant_ori,
                    "original_node_count": fp.get("expected_node_count"),
                    "unified_node_count": fp.get("expected_node_count"),
                    "edge_count": 0,
                    "original_labels": list(fp.get("preserve_labels") or []),
                    "unified_labels": list(fp.get("preserve_labels") or []),
                    "required_assets": fp.get("required_assets", []),
                    "placed_asset_counts": {},
                    "unbound_required_assets": [],
                    "node_bindings": [],
                    "viewBox": f"0 0 {pw} {ph}",
                }
            else:
                if act == "unify_existing":
                    if not src_svg or not src_svg.is_file():
                        raise FileNotFoundError(f"Missing source_svg for unify_existing figure '{fid}': {fp.get('source_svg')}")
                    svg_xml, meta = unify_existing_svg(src_svg, fp, style_cfg, asset_catalog, global_rules)
                elif act in {"unify_raster", "hybrid_image_edit"}:
                    base_ras = src_raster if (src_raster and src_raster.is_file()) else (Path(ap_cand["approved_png"]) if ap_cand else None)
                    if base_ras is None or not base_ras.is_file():
                        raise FileNotFoundError(f"Missing source_raster for figure '{fid}': {fp.get('source_raster')}")
                    svg_xml, meta = unify_raster_panel_svg(base_ras, fp, style_cfg, asset_catalog, approved_candidate=ap_cand)
                else:
                    svg_xml, meta = synthesize_figure_svg(fp, style_cfg, asset_catalog, sibling_orientation=series_dominant_ori)

                assert final_svg_path is not None
                staged_svg = _staged_for(final_svg_path)
                _atomic_write_text(staged_svg, svg_xml + ("\n" if not svg_xml.endswith("\n") else ""))
                staged_moves.append((staged_svg, final_svg_path))

                png_info = None
                if final_png_path is not None:
                    staged_png = _staged_for(final_png_path)
                    slot_bbs = [
                        tuple(sl["world_bbox"])
                        for nb in meta.get("node_bindings", [])
                        for sl in nb.get("slots", [])
                        if isinstance(sl.get("world_bbox"), list) and len(sl["world_bbox"]) == 4
                    ]
                    requested_dpi = int(fp.get("preview_dpi") or plan.get("preview_dpi") or 300)
                    if not (1 <= requested_dpi <= 2400):
                        raise ValueError(f"Invalid preview_dpi={requested_dpi} for {fid}")
                    png_info = render_svg_to_png(svg_xml, staged_png, dpi=requested_dpi, required_world_bboxes=slot_bbs)  # type: ignore[arg-type]
                    png_info["path"] = str(final_png_path)
                    staged_moves.append((staged_png, final_png_path))

            rec = {
                **meta,
                "output_svg": str(final_svg_path) if final_svg_path else None,
                "output_svg_rel": fp.get("output_svg") if final_svg_path else None,
                "output_png": str(final_png_path) if (final_png_path and png_info) else None,
                "output_png_rel": (fp.get("output_png") or str(final_png_path.relative_to(resolved_out_root)).replace("\\", "/")) if (final_png_path and png_info) else None,
                "png_render": png_info,
            }
            build_records.append(rec)

        # Build lossless v3 `asset_stage_mapping` preserving series defaults vs stage-local overrides!
        series_object_bindings: dict[str, str] = dict(plan.get("object_asset_bindings") or {})
        stage_object_bindings_out: dict[str, dict[str, str]] = {}
        for fp, r in zip(figures, build_records):
            st_ov = dict(fp.get("stage_object_bindings") or {})
            if st_ov:
                stage_object_bindings_out[r["figure_id"]] = st_ov
            for ra in r.get("required_assets") or []:
                if ra.get("object_type") and ra.get("asset_id") and int(ra.get("required_count", 1)) > 0:
                    ot_l = str(ra["object_type"]).strip().lower()
                    if ra.get("scope") == "stage_override" or ot_l in st_ov:
                        stage_object_bindings_out.setdefault(r["figure_id"], {})[ot_l] = str(ra["asset_id"])
                    elif ot_l not in series_object_bindings:
                        series_object_bindings[ot_l] = str(ra["asset_id"])

        try:
            rel_style_ref = os.path.relpath(style_out_path, mapping_out_path.parent).replace("\\", "/")
        except Exception:
            rel_style_ref = style_out_path.name

        asset_stage_mapping = {
            "schema_version": "2.0",
            "series_id": str(plan.get("series_id") or plan.get("case_id") or "scientific-figure-series"),
            "style_id": style_cfg["style_id"],
            "series_layout_orientation": series_dominant_ori,
            "object_asset_bindings": series_object_bindings,
            "stage_object_bindings": stage_object_bindings_out,
            "asset_catalog": asset_catalog,
            "stage_mappings": [
                {
                    "order": idx_r + 1,
                    "figure_id": r["figure_id"],
                    "operation": r.get("operation", "keep"),
                    "action": r["action"],
                    "source_svg": r.get("source_svg"),
                    "source_raster": r.get("source_raster"),
                    "approved_ai_raster": r.get("approved_ai_raster"),
                    "image_gen_consumed": bool(r.get("image_gen_consumed", False)),
                    "output_svg": r["output_svg_rel"],
                    "output_png": r["output_png_rel"],
                    "layout_orientation": r["layout_orientation"],
                    "preview_dpi": (r.get("png_render") or {}).get("dpi"),
                    "node_count": r["unified_node_count"],
                    "edge_count": r["edge_count"],
                    "required_assets": r.get("required_assets", []),
                    "stage_object_bindings": stage_object_bindings_out.get(r["figure_id"], {}),
                    "placed_asset_counts": r["placed_asset_counts"],
                    "node_bindings": r.get("node_bindings", []),
                    "preserved_labels": r["unified_labels"],
                }
                for idx_r, r in enumerate(build_records)
            ],
            "reuse_protocol": {
                "style_config_ref": rel_style_ref,
                "how_to_extend": (
                    "Patch `series_plan.json` via `series_toolkit.py validate-plan --patch ...` keyed by stable `figure_id`, "
                    "then run `series_toolkit.py build --strict --case /input/case.json`."
                ),
            },
        }

        staged_style = _staged_for(style_out_path)
        staged_map = _staged_for(mapping_out_path)
        _write_config_json_or_yaml(staged_style, style_cfg)
        _write_config_json_or_yaml(staged_map, asset_stage_mapping)
        staged_moves.append((staged_style, style_out_path))
        staged_moves.append((staged_map, mapping_out_path))

        canon_style = resolved_out_root / "style_config.json"
        canon_map = resolved_out_root / "asset_stage_mapping.json"
        if style_out_path != canon_style and canon_style not in claimed_paths:
            st_cs = _staged_for(canon_style)
            atomic_write_json(st_cs, style_cfg)
            staged_moves.append((st_cs, canon_style))
        if mapping_out_path != canon_map and canon_map not in claimed_paths:
            st_cm = _staged_for(canon_map)
            atomic_write_json(st_cm, asset_stage_mapping)
            staged_moves.append((st_cm, canon_map))

        # 5. All staged files built cleanly -> Atomically commit every file into `output_dir`!
        for src_st, dst_fin in staged_moves:
            dst_fin.parent.mkdir(parents=True, exist_ok=True)
            os.replace(src_st, dst_fin)
    finally:
        if stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)

    # Render publication contact sheet across final built panels!
    cs_info = render_series_contact_sheet(
        [
            {
                "figure_id": r["figure_id"],
                "action": r["action"],
                "png_path": r.get("output_png"),
                "svg_path": r.get("output_svg"),
            }
            for r in build_records
        ],
        wdir / "contact_sheet.png",
    )

    summary = {
        "case_id": plan.get("case_id"),
        "series_id": asset_stage_mapping["series_id"],
        "style_id": style_cfg["style_id"],
        "series_layout_orientation": series_dominant_ori,
        "figure_count": len(build_records),
        "style_config_path": str(style_out_path),
        "asset_stage_mapping_path": str(mapping_out_path),
        "contact_sheet": cs_info,
        "image_gen_report": ig_report,
        "figures": build_records,
    }
    atomic_write_json(wdir / "build_summary.json", summary)
    atomic_write_json(wdir / "asset_stage_mapping.json", asset_stage_mapping)
    atomic_write_json(wdir / "style_config.json", style_cfg)
    atomic_write_json(wdir / "asset_catalog_full.json", asset_catalog)
    atomic_write_json(
        wdir / "image_gen_plan.json",
        compile_image_gen_plan(figures, style_cfg, asset_catalog, res_manifest, frozen_evidence=frozen_ev),
    )
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description="Unify existing SVGs, compose verified AI/raster panels, synthesize stages & render PNGs (v3)")
    ap.add_argument("--plan", type=Path, required=True, help="Path to series_plan.json")
    ap.add_argument("--output", type=Path, required=True, help="Output directory (/app/output)")
    ap.add_argument("--work", type=Path, default=None)
    ap.add_argument("--invoke-image-tool", action="store_true")
    args = ap.parse_args()
    res = execute_series_build(args.plan, args.output, args.work, invoke_image_tool=args.invoke_image_tool)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
