#!/usr/bin/env python3
"""Independent Source-vs-Output 4-Dimension Series Figure Consistency Auditor (v3).

Upgrades over v2 (closing every P0 #2 audit gap):
1. Compares built figures against pre-mutation `frozen_source_evidence.json` (and independent source SVG
   re-parsing) rather than trusting builder-reported counts.
2. Per-node & per-slot geometric + ID asset verification:
   - Catches swapped assets between nodes even when figure totals match!
   - Rejects ancestor-hidden, CSS-hidden (`display:none`, `visibility:hidden`, `opacity:0`), clipped-out,
     or off-canvas `<use>` instances, and flags unexpected/extra instances as well as missing ones!
   - Enforces `required_count == 0` prohibitions, verifies canonical `<symbol>` definition SHA-256 hashes,
     verifies rendered PNG pixel ink inside expected icon slot bboxes, and confirms unrelated scientific
     `<use>` elements survived untouched.
3. Exact normalized label run multiplicity verification (no `in joined_out_corpus` fail-open bypass —
   losing one of two `350 °C` labels deterministically FAILS!).
4. Independent directed edge connectivity & directionality verification from output SVG geometry + markers/
   arrowheads (reversing `n1 -> n2` into `n2 -> n1` deterministically FAILS even when endpoints exist!).
5. Protected SVG layer (internal plot curves, bare scientific circles, embedded images) & raster ROI pixel
   preservation checks, plus explicit `pass` / `fail` / `unverified` status per check.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import re
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any

from contract_guard import _fallback_parse_nested_yaml, atomic_write_json
from image_gen_orchestrator import _compute_region_rmse
from style_and_asset_extractor import (
    _canonical_symbol_hash,
    analyze_svg_structure_for_evidence,
    load_full_asset_catalog_for_plan,
)
from svg_geometry_and_css import (
    IDENTITY_AFFINE,
    NON_RENDERED_CONTAINERS,
    SHAPE_TAGS,
    XLINK_NS,
    apply_mat,
    compute_cascaded_styles,
    compute_world_geometry,
    connector_endpoints_and_tangents_world,
    extract_id_references_from_text,
    hex_to_rgb,
    infer_layout_orientation_from_nodes,
    is_element_effectively_hidden,
    local_tag,
    normalize_hex_color,
    parse_number_list,
    parse_numeric_px,
    parse_viewbox,
)
from svg_series_unifier import collect_svg_texts


def _allowed_colors_from_style(style_cfg: dict[str, Any]) -> set[str]:
    allowed: set[str] = set()
    for v in (style_cfg.get("palette") or {}).values():
        nh = normalize_hex_color(v)
        if nh:
            allowed.add(nh)
    for role_dict in (style_cfg.get("semantic_roles") or {}).values():
        if isinstance(role_dict, dict):
            for v in role_dict.values():
                nh = normalize_hex_color(v)
                if nh:
                    allowed.add(nh)
    nh_conn = normalize_hex_color((style_cfg.get("connectors") or {}).get("stroke_color"))
    if nh_conn:
        allowed.add(nh_conn)
    nh_txt = normalize_hex_color((style_cfg.get("typography") or {}).get("text_color"))
    if nh_txt:
        allowed.add(nh_txt)
    return allowed


def _load_json_or_yaml(path: Path) -> Any:
    raw = path.read_text(encoding="utf-8")
    if path.suffix.lower() in {".yaml", ".yml"}:
        try:
            import yaml  # type: ignore

            return yaml.safe_load(raw)
        except Exception:
            return _fallback_parse_nested_yaml(raw)
    return json.loads(raw)


def _check_png_preview_and_slots(
    png_path: Path,
    svg_vb: tuple[float, float, float, float] | None = None,
    slot_bboxes: list[dict[str, Any]] | None = None,
    bg_rgb: tuple[int, int, int] = (255, 255, 255),
) -> dict[str, Any]:
    if not png_path.is_file() or png_path.stat().st_size == 0:
        return {"exists": False, "valid": False, "non_blank": False, "blank_slots": [], "error": "PNG file missing or empty"}
    try:
        from PIL import Image, ImageStat

        with Image.open(png_path) as im:
            im.load()
            fmt_ok = im.format == "PNG"
            rgb = im.convert("RGB")
            w, h = rgb.size
            stat = ImageStat.Stat(rgb)
            max_std = max(stat.stddev) if stat.stddev else 0.0

            blank_slots: list[str] = []
            if svg_vb and slot_bboxes:
                vx, vy, vw, vh = svg_vb
                sx = w / max(1.0, vw)
                sy = h / max(1.0, vh)
                for sl in slot_bboxes:
                    wb = sl.get("world_bbox")
                    if not isinstance(wb, (list, tuple)) or len(wb) < 4:
                        continue
                    px0 = max(0, int(math.floor((wb[0] - vx) * sx)))
                    py0 = max(0, int(math.floor((wb[1] - vy) * sy)))
                    px1 = min(w, int(math.ceil((wb[2] - vx) * sx)))
                    py1 = min(h, int(math.ceil((wb[3] - vy) * sy)))
                    if px1 - px0 < 3 or py1 - py0 < 3:
                        blank_slots.append(str(sl.get("slot_id") or "tiny_slot"))
                        continue
                    crop_b = rgb.crop((px0, py0, px1, py1)).tobytes()
                    has_ink = any(
                        (abs(crop_b[i] - bg_rgb[0]) + abs(crop_b[i + 1] - bg_rgb[1]) + abs(crop_b[i + 2] - bg_rgb[2])) > 24
                        for i in range(0, len(crop_b), 3)
                    )
                    if not has_ink:
                        blank_slots.append(str(sl.get("slot_id") or "slot"))

            return {
                "exists": True,
                "valid": fmt_ok and w >= 120 and h >= 80,
                "non_blank": max_std > 1.5,
                "width": w,
                "height": h,
                "max_channel_stddev": round(max_std, 2),
                "blank_slots": blank_slots,
            }
    except Exception as exc:
        return {"exists": True, "valid": False, "non_blank": False, "blank_slots": [], "error": f"PNG decode failed: {exc}"}


def _extract_output_directed_edges(
    root: ET.Element,
    cascaded: dict[ET.Element, dict[str, str]],
    parent_map: dict[ET.Element, ET.Element],
    bboxes: dict[ET.Element, tuple[float, float, float, float]],
    world_mats: dict[ET.Element, Any],
    node_bboxes: dict[str, tuple[float, float, float, float]],
) -> list[tuple[str, str]]:
    """Extract directed `(from_node_id, to_node_id)` pairs independently from output SVG connector geometry & arrowheads!"""
    arrowhead_tips: list[tuple[float, float, tuple[float, float] | None]] = []
    connectors: list[ET.Element] = []

    for el in root.iter():
        if el is root or is_element_effectively_hidden(el, cascaded, parent_map):
            continue
        cls_set = set((el.get("class") or "").split())
        tag = local_tag(el)
        if "sci-arrowhead" in cls_set or (tag == "polygon" and el in bboxes and (bboxes[el][2] - bboxes[el][0]) <= 20.0 and (bboxes[el][3] - bboxes[el][1]) <= 20.0):
            bb = bboxes.get(el)
            if bb:
                nums = parse_number_list(el.get("points"))
                wmat = world_mats.get(el, IDENTITY_AFFINE)
                verts = [apply_mat(wmat, nums[k], nums[k + 1]) for k in range(0, len(nums) - 1, 2)] if len(nums) >= 6 else []
                tip_dir: tuple[float, float] | None = None
                if len(verts) == 3:
                    # In our isosceles arrowhead triangle `(tip, base_left, base_right)`, the two equal sides meet at `tip`!
                    d01 = math.hypot(verts[0][0] - verts[1][0], verts[0][1] - verts[1][1])
                    d02 = math.hypot(verts[0][0] - verts[2][0], verts[0][1] - verts[2][1])
                    d12 = math.hypot(verts[1][0] - verts[2][0], verts[1][1] - verts[2][1])
                    diffs = [(abs(d01 - d02), 0, 1, 2), (abs(d01 - d12), 1, 0, 2), (abs(d02 - d12), 2, 0, 1)]
                    _, tip_i, b1_i, b2_i = min(diffs, key=lambda x: x[0])
                    mx = 0.5 * (verts[b1_i][0] + verts[b2_i][0])
                    my = 0.5 * (verts[b1_i][1] + verts[b2_i][1])
                    vx_d, vy_d = verts[tip_i][0] - mx, verts[tip_i][1] - my
                    vm = math.hypot(vx_d, vy_d)
                    if vm > 1e-5:
                        tip_dir = (vx_d / vm, vy_d / vm)
                    arrowhead_tips.append((verts[tip_i][0], verts[tip_i][1], tip_dir))
                else:
                    arrowhead_tips.append((0.5 * (bb[0] + bb[2]), 0.5 * (bb[1] + bb[3]), None))
        elif "sci-connector" in cls_set:
            connectors.append(el)

    def _nearest_node(pt: tuple[float, float], tol: float = 28.0) -> str | None:
        best_id: str | None = None
        best_dist = tol
        for nid, nbb in node_bboxes.items():
            dx = 0.0 if nbb[0] <= pt[0] <= nbb[2] else min(abs(pt[0] - nbb[0]), abs(pt[0] - nbb[2]))
            dy = 0.0 if nbb[1] <= pt[1] <= nbb[3] else min(abs(pt[1] - nbb[1]), abs(pt[1] - nbb[3]))
            d = math.hypot(dx, dy)
            if d <= best_dist:
                best_dist = d
                best_id = nid
        return best_id

    directed_out: list[tuple[str, str]] = []
    for conn in connectors:
        ep_info = connector_endpoints_and_tangents_world(conn, world_mats.get(conn, IDENTITY_AFFINE))
        if ep_info is None:
            continue
        p1, p2, s_dir, e_dir = ep_info
        u_id = _nearest_node(p1)
        v_id = _nearest_node(p2)
        if not u_id or not v_id:
            continue

        eff = cascaded.get(conn, {})
        me = (eff.get("marker-end") or conn.get("marker-end") or "").strip().lower()
        ms = (eff.get("marker-start") or conn.get("marker-start") or "").strip().lower()
        has_end_marker = bool(me) and me != "none"
        has_start_marker = bool(ms) and ms != "none"

        has_end_poly = any(
            math.hypot(tx - p2[0], ty - p2[1]) <= 18.0 and (tdir is None or (tdir[0] * e_dir[0] + tdir[1] * e_dir[1]) >= 0.25)
            for tx, ty, tdir in arrowhead_tips
        )
        has_start_poly = any(
            math.hypot(tx - p1[0], ty - p1[1]) <= 18.0 and (tdir is None or (tdir[0] * (-s_dir[0]) + tdir[1] * (-s_dir[1])) >= 0.25)
            for tx, ty, tdir in arrowhead_tips
        )

        end_head = has_end_marker or has_end_poly
        start_head = has_start_marker or has_start_poly
        if end_head and start_head:
            directed_out.append((u_id, v_id))
            directed_out.append((v_id, u_id))
        elif start_head and not end_head:
            directed_out.append((v_id, u_id))
        elif end_head:
            directed_out.append((u_id, v_id))

    return directed_out


def _count_label_occurrences_in_texts(norm_lbl: str, out_texts: list[str], out_exact_counter: Counter[str]) -> int:
    """Count exact or token-contained occurrences across visible `<text>` runs so multiplicity `2` requires 2 real occurrences!"""
    exact_c = out_exact_counter.get(norm_lbl, 0)
    if exact_c > 0:
        # Also add occurrences where `norm_lbl` appears inside composite `<text>` lines beyond exact matches
        sub_c = sum(t.count(norm_lbl) for t in out_texts if t != norm_lbl)
        return exact_c + sub_c
    return sum(t.count(norm_lbl) for t in out_texts)


def audit_series(
    plan_path: Path,
    build_summary_path: Path | None,
    output_dir: Path,
) -> dict[str, Any]:
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    plan_dir = plan_path.parent
    style_cfg = plan["style_config"]
    full_catalog = load_full_asset_catalog_for_plan(plan, plan_dir)

    expected_font = str(style_cfg["typography"]["font_family"]).strip()
    expected_node_sw = float(style_cfg["geometry"]["node_stroke_width"])
    expected_conn_sw = float(style_cfg["geometry"]["connector_stroke_width"])
    allowed_colors = _allowed_colors_from_style(style_cfg)
    bg_rgb = hex_to_rgb(normalize_hex_color(style_cfg["palette"].get("canvas_bg")) or "#FFFFFF")

    ev_path = plan_dir / str(plan.get("frozen_evidence_ref") or "frozen_source_evidence.json")
    frozen_ev_map: dict[str, dict[str, Any]] = {}
    if ev_path.is_file():
        try:
            ev_obj = json.loads(ev_path.read_text(encoding="utf-8"))
            if isinstance(ev_obj.get("figures"), dict):
                frozen_ev_map = ev_obj["figures"]
        except Exception:
            pass

    bs = {}
    build_map: dict[str, dict[str, Any]] = {}
    if build_summary_path and build_summary_path.is_file():
        bs = json.loads(build_summary_path.read_text(encoding="utf-8"))
        for r in bs.get("figures", []):
            build_map[str(r["figure_id"])] = r

    asset_mismatches: list[dict[str, Any]] = []
    per_node_asset_mismatches: list[dict[str, Any]] = []
    hidden_or_off_canvas_instances: list[dict[str, Any]] = []
    prohibited_violations: list[dict[str, Any]] = []
    symbol_hash_mismatches: list[dict[str, Any]] = []
    unbound_assets: list[dict[str, Any]] = []
    dangling_symbol_refs: list[dict[str, Any]] = []

    font_drift: list[dict[str, Any]] = []
    palette_drift: list[dict[str, Any]] = []
    stroke_drift: list[dict[str, Any]] = []

    missing_labels: list[dict[str, Any]] = []
    orientation_mismatches: list[dict[str, Any]] = []
    node_count_mismatches: list[dict[str, Any]] = []
    unresolved_edges: list[dict[str, Any]] = []
    edge_direction_mismatches: list[dict[str, Any]] = []
    protected_layer_violations: list[dict[str, Any]] = []

    deliverable_errors: list[str] = []
    masters = (bs.get("image_gen_report") or {}).get("approved_role_masters") or {}
    for aid, master in masters.items():
        if aid not in (plan.get("regenerate_role_masters") or []):
            deliverable_errors.append(f"Unplanned generated asset: {aid}")
            continue
        full_catalog[aid] = {**full_catalog.get(aid, {}), "source_kind":"verified_generated_master",
                             "symbol_id":master["symbol_id"], "definition_sha256":master["definition_sha256"],
                             "image_sha256":master["sha256"]}
    figure_reports: list[dict[str, Any]] = []

    planned_figures = plan.get("figures") or []
    if not planned_figures:
        deliverable_errors.append("Series plan contains zero figures (empty series).")

    if plan.get("require_image_gen") and not any(row.get("image_gen_consumed") for row in build_map.values()):
        deliverable_errors.append("A verified image-model output was required but not composed into the series.")
    for fp in planned_figures:
        fid = str(fp["figure_id"])
        if fp.get("require_image_gen") and not build_map.get(fid,{}).get("image_gen_consumed"):
            deliverable_errors.append(f"{fid}: Required model-generated artwork was not consumed.")
        act = str(fp.get("action") or "synthesize_new")
        brec = build_map.get(fid, {})
        fev = frozen_ev_map.get(fid)
        if fev is None and act == "unify_existing" and fp.get("source_svg") and Path(fp["source_svg"]).is_file():
            fev = analyze_svg_structure_for_evidence(Path(fp["source_svg"]))

        png_rel = fp.get("output_png")
        svg_rel = fp.get("output_svg")
        svg_path = (Path(svg_rel) if Path(svg_rel).is_absolute() else (output_dir / svg_rel)) if svg_rel else None
        png_path = (Path(png_rel) if Path(png_rel).is_absolute() else (output_dir / png_rel)) if png_rel else (svg_path.with_suffix(".png") if svg_path else output_dir / f"figures/{fid}.png")

        # Pure PNG deliverable route
        if act == "pure_png":
            from raster_slots import check_published_png,exact_slots
            png_rep = _check_png_preview_and_slots(png_path, bg_rgb=bg_rgb)
            try:
                slot_errors=check_published_png(png_path,fp,brec.get("node_bindings",[]))
            except (OSError,TypeError,KeyError,ValueError) as exc:
                slot_errors=[str(exc)]
            deliverable_errors.extend(f"{fid}: {reason}" for reason in slot_errors)
            if slot_errors and exact_slots(fp):
                asset_mismatches.append({"figure_id":fid,"reason":slot_errors})
            if not (png_rep.get("exists") and png_rep.get("valid") and png_rep.get("non_blank")):
                deliverable_errors.append(f"{fid}: invalid or blank pure PNG deliverable at {png_path}")
            if fp.get("source_raster") and Path(fp["source_raster"]).is_file() and png_rep.get("valid"):
                for reg in fp.get("protected_regions") or []:
                    rmse = _compute_region_rmse(Path(fp["source_raster"]), png_path, reg)
                    if rmse > float(reg.get("max_rmse", 8.0)):
                        protected_layer_violations.append({"figure_id": fid, "region_id": reg.get("id", "plot"), "rmse": round(rmse, 2)})
            figure_reports.append(
                {
                    "figure_id": fid,
                    "action": act,
                    "svg_path": None,
                    "png_path": str(png_path),
                    "node_count": fp.get("expected_node_count"),
                    "layout_orientation": fp.get("layout_orientation") or style_cfg["layout_rules"]["default_orientation"],
                    "text_label_count": len(fp.get("preserve_labels") or []),
                    "asset_instances": brec.get("placed_asset_counts",{}) if not slot_errors else {},
                    "missing_labels": [],
                    "png_check": {"required": True, **png_rep},
                    "check_statuses": {
                        "asset_placement": ("fail" if slot_errors else "pass") if exact_slots(fp) else "unverified",
                        "style_uniformity": "unverified",
                        "label_preservation": "unverified" if fp.get("preserve_labels") else "pass",
                        "protected_regions": "fail" if any(v["figure_id"] == fid for v in protected_layer_violations) else ("pass" if fp.get("protected_regions") else "unverified"),
                        "deliverable": "pass" if png_rep.get("valid") and png_rep.get("non_blank") else "fail",
                    },
                }
            )
            continue

        if svg_path is None or not svg_path.is_file() or svg_path.stat().st_size == 0:
            deliverable_errors.append(f"{fid}: missing output SVG {svg_path}")
            continue

        try:
            root = ET.parse(svg_path).getroot()
        except Exception as exc:
            deliverable_errors.append(f"{fid}: malformed SVG XML ({exc})")
            continue

        for ub in brec.get("unbound_required_assets") or []:
            unbound_assets.append({"figure_id": fid, **ub})
        for ue in brec.get("unresolved_edges") or []:
            unresolved_edges.append({"figure_id": fid, **ue})

        cascaded, parent_map = compute_cascaded_styles(root)
        bboxes, world_mats, _ = compute_world_geometry(root, cascaded)
        vx, vy, vw, vh = parse_viewbox(
            root.get("viewBox"),
            parse_numeric_px(root.get("width"), 800.0),
            parse_numeric_px(root.get("height"), 400.0),
        )
        canvas_box = (vx, vy, vx + vw, vy + vh)

        defined_ids: set[str] = set()
        defs_symbols: dict[str, ET.Element] = {}
        defs_ancestors: set[ET.Element] = set()
        clip_bboxes_by_id: dict[str, tuple[float, float, float, float]] = {}

        for el in root.iter():
            eid = el.get("id")
            if eid:
                defined_ids.add(str(eid))
                if local_tag(el) == "symbol":
                    defs_symbols[str(eid)] = el
                elif local_tag(el) == "clipPath":
                    # Compute local clip union bbox if simple rects
                    c_xs: list[float] = []
                    c_ys: list[float] = []
                    for cch in list(el):
                        if local_tag(cch) == "rect":
                            rx = parse_numeric_px(cch.get("x"), 0.0)
                            ry = parse_numeric_px(cch.get("y"), 0.0)
                            rw = parse_numeric_px(cch.get("width"), 0.0)
                            rh = parse_numeric_px(cch.get("height"), 0.0)
                            c_xs.extend([rx, rx + rw])
                            c_ys.extend([ry, ry + rh])
                    if c_xs and c_ys:
                        clip_bboxes_by_id[str(eid)] = (min(c_xs), min(c_ys), max(c_xs), max(c_ys))
            if local_tag(el) in NON_RENDERED_CONTAINERS:
                for sub in el.iter():
                    defs_ancestors.add(sub)

        # Verify full `#id` and `url('#id')` reference integrity across attributes & `<style>`
        for el in root.iter():
            href = (el.get("href") or el.get(f"{{{XLINK_NS}}}href") or el.get("xlink:href") or "").strip()
            if href.startswith("#") and href[1:] not in defined_ids:
                dangling_symbol_refs.append({"figure_id": fid, "href": href})
            for attr_v in el.attrib.values():
                for um in extract_id_references_from_text(attr_v):
                    if um not in defined_ids:
                        dangling_symbol_refs.append({"figure_id": fid, "href": f"url(#{um})"})
            if local_tag(el) == "style" and el.text:
                for um in extract_id_references_from_text(el.text):
                    if um not in defined_ids:
                        dangling_symbol_refs.append({"figure_id": fid, "href": f"style:url(#{um})"})

        # Discover `.sci-node` elements and their world bboxes first
        node_elements: list[ET.Element] = []
        node_bboxes: dict[str, tuple[float, float, float, float]] = {}
        node_otypes: dict[str, str] = {}
        managed_primary_shapes: set[ET.Element] = set()

        for el in root.iter():
            if el in defs_ancestors or el is root or is_element_effectively_hidden(el, cascaded, parent_map):
                continue
            cls_tokens = set((el.get("class") or "").split())
            if "sci-node" in cls_tokens:
                node_elements.append(el)
                nid = str(el.get("data-node-id") or el.get("id") or f"node_{len(node_elements)}")
                if el in bboxes:
                    node_bboxes[nid] = bboxes[el]
                node_otypes[nid] = str(el.get("data-object-type") or el.get("data-role") or "")
                if local_tag(el) in SHAPE_TAGS:
                    managed_primary_shapes.add(el)
                else:
                    for ch in list(el):
                        if local_tag(ch) in SHAPE_TAGS:
                            managed_primary_shapes.add(ch)
                            break
            if cls_tokens & {"sci-node-box", "sci-stage-container", "sci-connector"}:
                managed_primary_shapes.add(el)

        # 1. Inspect ALL `<use>` instances (separating main-diagram vs legend, checking ancestor/CSS hiding, clipping, off-canvas, and node containment!)
        use_counts_by_asset: Counter[str] = Counter()
        use_counts_exact_pair: Counter[tuple[str, str]] = Counter()
        actual_per_node_assets: dict[str, Counter[str]] = {nid: Counter() for nid in node_bboxes}
        visible_unrelated_uses: list[str] = []
        slot_bboxes_for_png: list[dict[str, Any]] = []

        for el in root.iter():
            if el in defs_ancestors or local_tag(el) != "use":
                continue
            href = (el.get("href") or el.get(f"{{{XLINK_NS}}}href") or el.get("xlink:href") or "").strip().lstrip("#")
            cls_u = set((el.get("class") or "").split())
            is_managed_inst = "sci-asset-instance" in cls_u or bool(el.get("data-asset-id")) or href.startswith("asset-")

            # Check if inside legend group
            in_legend = False
            cur_p = parent_map.get(el)
            while cur_p is not None:
                if "sci-legend-asset-group" in (cur_p.get("class") or ""):
                    in_legend = True
                    break
                cur_p = parent_map.get(cur_p)

            hidden = is_element_effectively_hidden(el, cascaded, parent_map)
            ubb = bboxes.get(el)

            # Check ancestor/self clip-path clipping out the `<use>`
            clipped_out = False
            cur_cp: ET.Element | None = el
            while cur_cp is not None and not clipped_out:
                cp_val = cascaded.get(cur_cp, {}).get("clip-path") or cur_cp.get("clip-path") or ""
                for cid in extract_id_references_from_text(cp_val):
                    if cid in clip_bboxes_by_id and ubb is not None:
                        cb_loc = clip_bboxes_by_id[cid]
                        wmat_cp = world_mats.get(cur_cp, IDENTITY_AFFINE)
                        c0 = apply_mat(wmat_cp, cb_loc[0], cb_loc[1])
                        c1 = apply_mat(wmat_cp, cb_loc[2], cb_loc[3])
                        wx0, wx1 = sorted((c0[0], c1[0]))
                        wy0, wy1 = sorted((c0[1], c1[1]))
                        if ubb[2] <= wx0 + 0.5 or ubb[0] >= wx1 - 0.5 or ubb[3] <= wy0 + 0.5 or ubb[1] >= wy1 - 0.5:
                            clipped_out = True
                cur_cp = parent_map.get(cur_cp)

            off_canvas = False
            if ubb is None or (ubb[2] - ubb[0]) < 1.0 or (ubb[3] - ubb[1]) < 1.0:
                off_canvas = True
            elif ubb[2] <= canvas_box[0] + 1.0 or ubb[0] >= canvas_box[2] - 1.0 or ubb[3] <= canvas_box[1] + 1.0 or ubb[1] >= canvas_box[3] - 1.0:
                off_canvas = True

            if not is_managed_inst:
                if not hidden and not off_canvas and not clipped_out:
                    visible_unrelated_uses.append(href)
                continue

            aid = str(el.get("data-asset-id") or href.removeprefix("asset-"))
            if hidden or clipped_out or off_canvas:
                hidden_or_off_canvas_instances.append(
                    {
                        "figure_id": fid,
                        "asset_id": aid,
                        "slot_id": el.get("data-slot-id"),
                        "reason": "hidden_by_css_or_ancestor" if hidden else ("clipped_out" if clipped_out else "off_canvas"),
                    }
                )
                continue

            if in_legend:
                continue

            use_counts_by_asset[aid] += 1
            use_counts_exact_pair[(aid, href)] += 1
            assert ubb is not None
            slot_bboxes_for_png.append({"slot_id": el.get("data-slot-id") or aid, "asset_id": aid, "world_bbox": list(ubb)})

            # Geometrically locate containing `.sci-node` AND cross-check `data-node-id`!
            ucx, ucy = 0.5 * (ubb[0] + ubb[2]), 0.5 * (ubb[1] + ubb[3])
            geom_host_nid: str | None = None
            for nid, nbb in node_bboxes.items():
                if (nbb[0] - 4.0 <= ucx <= nbb[2] + 4.0) and (nbb[1] - 4.0 <= ucy <= nbb[3] + 4.0):
                    geom_host_nid = nid
                    break
            decl_nid = el.get("data-node-id")
            if decl_nid and geom_host_nid and decl_nid != geom_host_nid:
                per_node_asset_mismatches.append(
                    {
                        "figure_id": fid,
                        "asset_id": aid,
                        "declared_node_id": decl_nid,
                        "geometric_node_id": geom_host_nid,
                        "reason": "icon_placed_inside_wrong_node_bbox",
                    }
                )
            host_nid = geom_host_nid or (decl_nid if decl_nid in actual_per_node_assets else None)
            if host_nid is not None:
                actual_per_node_assets[host_nid][aid] += 1
            elif node_bboxes:
                per_node_asset_mismatches.append(
                    {
                        "figure_id": fid,
                        "asset_id": aid,
                        "world_center": [round(ucx, 2), round(ucy, 2)],
                        "reason": "icon_outside_all_semantic_nodes",
                    }
                )

        # Check canonical `<symbol>` definition hash integrity for all placed assets
        for aid_used in use_counts_by_asset:
            cat_entry = full_catalog.get(aid_used)
            if cat_entry:
                sym_id = cat_entry["symbol_id"]
                expected_hash = cat_entry.get("definition_sha256")
                sym_el = defs_symbols.get(sym_id)
                if cat_entry.get("source_kind") == "verified_generated_master" and cat_entry.get("image_sha256"):
                    try:
                        images = [n for n in sym_el.iter() if local_tag(n) == "image"] if sym_el is not None else []
                        uri = images[0].get("href", "") if len(images) == 1 else ""
                        data = base64.b64decode(uri.split(",", 1)[1], validate=True)
                        if hashlib.sha256(data).hexdigest() != cat_entry["image_sha256"]:
                            raise ValueError("embedded master bytes differ")
                    except (ValueError, IndexError):
                        symbol_hash_mismatches.append({"figure_id": fid, "asset_id":aid_used,
                                                       "reason":"approved_master_not_embedded_unchanged"})
                if sym_el is not None and expected_hash and cat_entry.get("source_kind") != "external_raster":
                    actual_hash = _canonical_symbol_hash(ET.tostring(sym_el, encoding="unicode"))
                    if actual_hash != expected_hash:
                        symbol_hash_mismatches.append({"figure_id": fid, "asset_id": aid_used, "expected_hash": expected_hash, "actual_hash": actual_hash})

        # Check figure-level expected counts AND unexpected extra assets AND `0`-count prohibitions!
        expected_by_asset: Counter[str] = Counter()
        prohibited_assets: set[tuple[str | None, str]] = set()
        for ra in fp.get("required_assets", []):
            aid = str(ra["asset_id"])
            rcnt = int(ra.get("required_count", 1))
            if rcnt <= 0:
                prohibited_assets.add((str(ra["node_id"]) if ra.get("node_id") else None, aid))
            else:
                expected_by_asset[aid] += rcnt
        for nd in fp.get("nodes") or []:
            if int(nd.get("asset_count", 1)) == 0 and nd.get("asset_id"):
                prohibited_assets.add((str(nd["id"]), str(nd["asset_id"])))

        for p_nid, p_aid in prohibited_assets:
            viol_cnt = actual_per_node_assets.get(p_nid, Counter()).get(p_aid, 0) if p_nid else use_counts_by_asset.get(p_aid, 0)
            if viol_cnt > 0:
                prohibited_violations.append({"figure_id": fid, "node_id": p_nid, "asset_id": p_aid, "actual_count": viol_cnt})

        if fp.get("required_assets") or fp.get("nodes"):
            for aid, req_cnt in expected_by_asset.items():
                sym_id = full_catalog.get(aid, {}).get("symbol_id", f"asset-{aid}")
                actual_cnt = use_counts_exact_pair.get((aid, sym_id), 0)
                if actual_cnt != req_cnt:
                    asset_mismatches.append(
                        {
                            "figure_id": fid,
                            "asset_id": aid,
                            "symbol_id": sym_id,
                            "required_count": req_cnt,
                            "actual_count": actual_cnt,
                        }
                    )
            # Also catch unexpected extra assets that were never requested!
            for aid_act, cnt_act in use_counts_by_asset.items():
                if cnt_act > 0 and expected_by_asset.get(aid_act, 0) == 0:
                    asset_mismatches.append(
                        {
                            "figure_id": fid,
                            "asset_id": aid_act,
                            "required_count": 0,
                            "actual_count": cnt_act,
                            "reason": "unexpected_unrequested_asset",
                        }
                    )

        for ra in fp.get("required_assets", []):
            if not ra.get("node_id"):
                continue
            node, aid = str(ra["node_id"]), str(ra["asset_id"])
            expected = int(ra.get("required_count",1))
            observed = actual_per_node_assets.get(node,Counter()).get(aid,0)
            if observed != expected:
                per_node_asset_mismatches.append({"figure_id":fid,"node_id":node,"expected_asset_id":aid,
                                                  "expected_count":expected,"actual_count":observed})
        # Independent Per-Node Expected Binding Verification (catches swapped assets between nodes!)
        if fp.get("nodes"):
            for nd in fp["nodes"]:
                nid = str(nd["id"])
                exp_aid = str(nd.get("asset_id") or "")
                if nd.get("explicit_count") or not fp.get("required_assets"):
                    exp_cnt = int(nd.get("asset_count", 1))
                    act_cnt = actual_per_node_assets.get(nid, Counter()).get(exp_aid, 0) if exp_aid else 0
                    if exp_aid and act_cnt != exp_cnt:
                        per_node_asset_mismatches.append(
                            {
                                "figure_id": fid,
                                "node_id": nid,
                                "expected_asset_id": exp_aid,
                                "expected_count": exp_cnt,
                                "actual_assets_on_node": dict(actual_per_node_assets.get(nid, {})),
                            }
                        )
                elif exp_aid:
                    # Even without explicit per-node count, every asset placed on `nid` must match `nid`'s semantic binding!
                    wrong_on_node = {k: v for k, v in actual_per_node_assets.get(nid, {}).items() if k != exp_aid and v > 0}
                    if wrong_on_node:
                        per_node_asset_mismatches.append(
                            {
                                "figure_id": fid,
                                "node_id": nid,
                                "expected_asset_id": exp_aid,
                                "wrong_assets_on_node": wrong_on_node,
                            }
                        )
        elif fev and fev.get("semantic_nodes") and fp.get("required_assets"):
            # For `unify_existing`: cross-check each frozen node's `object_type` against the asset(s) actually placed inside its bbox!
            req_otype_to_aids: dict[str, set[str]] = {}
            for ra in fp.get("required_assets", []):
                if int(ra.get("required_count", 1)) > 0:
                    req_otype_to_aids.setdefault(str(ra.get("object_type") or "").lower(), set()).add(str(ra["asset_id"]))
            for f_nd in fev["semantic_nodes"]:
                fnid = str(f_nd["node_id"])
                f_ot = str(f_nd.get("object_type") or "").lower()
                if f_ot and f_ot in req_otype_to_aids:
                    allowed_aids = req_otype_to_aids[f_ot]
                    act_map = actual_per_node_assets.get(fnid, Counter())
                    wrong = {k: v for k, v in act_map.items() if k not in allowed_aids and v > 0}
                    if wrong or sum(act_map.get(a, 0) for a in allowed_aids) == 0:
                        per_node_asset_mismatches.append(
                            {
                                "figure_id": fid,
                                "node_id": fnid,
                                "node_object_type": f_ot,
                                "expected_asset_ids": sorted(allowed_aids),
                                "actual_assets_on_node": dict(act_map),
                            }
                        )

        # Verify unrelated scientific `<use>` elements from frozen source survived untouched
        if fev and fev.get("unrelated_uses"):
            exp_unrel = Counter(str(u.get("href") or "").lstrip("#") for u in fev["unrelated_uses"] if u.get("href"))
            act_unrel = Counter(visible_unrelated_uses)
            for uhref, ucnt in exp_unrel.items():
                if act_unrel.get(uhref, 0) < ucnt:
                    protected_layer_violations.append(
                        {"figure_id": fid, "kind": "deleted_unrelated_scientific_use", "href": f"#{uhref}", "expected": ucnt, "actual": act_unrel.get(uhref, 0)}
                    )

        # 2. Check cross-figure font, managed node/stage/connector palette, and stroke uniformity
        for el in root.iter():
            if el in defs_ancestors or el is root or is_element_effectively_hidden(el, cascaded, parent_map):
                continue
            tag = local_tag(el)
            eff = cascaded.get(el, {})
            if tag in {"text", "tspan"}:
                ff = (eff.get("font-family") or "").strip()
                if ff and ff != expected_font:
                    font_drift.append({"figure_id": fid, "found_font": ff, "expected_font": expected_font})
                ts_hex = normalize_hex_color(eff.get("stroke"))
                if ts_hex:
                    palette_drift.append({"figure_id": fid, "attr": "text-stroke", "color": ts_hex})

            if el in managed_primary_shapes:
                f_hex = normalize_hex_color(eff.get("fill"))
                s_hex = normalize_hex_color(eff.get("stroke"))
                if f_hex and f_hex not in allowed_colors:
                    palette_drift.append({"figure_id": fid, "attr": "fill", "color": f_hex})
                if s_hex and s_hex not in allowed_colors:
                    palette_drift.append({"figure_id": fid, "attr": "stroke", "color": s_hex})
                if eff.get("stroke-width"):
                    sw = parse_numeric_px(eff["stroke-width"], expected_node_sw)
                    allowed_sws = {
                        round(expected_node_sw, 2),
                        round(expected_conn_sw, 2),
                        round(float(style_cfg["geometry"]["container_stroke_width"]), 2),
                    }
                    if all(abs(sw - asw) > 0.15 for asw in allowed_sws):
                        stroke_drift.append({"figure_id": fid, "stroke_width": sw, "allowed": sorted(allowed_sws)})

        # 3. Independent Source-vs-Output Label Multiplicity, Directed Edges, Protected Layers, Orientation & Node Count
        out_texts = collect_svg_texts(root)
        out_exact_counter = Counter(out_texts)

        fig_missing_labels: list[str] = []
        expected_label_multiset: Counter[str] = Counter()
        if fev and fev.get("exact_label_runs"):
            for x in fev["exact_label_runs"]:
                nx = " ".join(str(x).split())
                if nx:
                    expected_label_multiset[nx] += 1
        elif act == "unify_existing" and fp.get("source_svg") and Path(fp["source_svg"]).is_file():
            src_root = ET.parse(fp["source_svg"]).getroot()
            for x in collect_svg_texts(src_root):
                nx = " ".join(str(x).split())
                if nx:
                    expected_label_multiset[nx] += 1

        for norm_lbl, req_occ in expected_label_multiset.items():
            act_occ = _count_label_occurrences_in_texts(norm_lbl, out_texts, out_exact_counter)
            if act_occ < req_occ:
                fig_missing_labels.append(norm_lbl)
                missing_labels.append({"figure_id": fid, "missing_label": norm_lbl, "expected_count": req_occ, "actual_count": act_occ})

        # Also check explicit `preserve_labels` list (counting multiplicity if an item is listed multiple times in `preserve_labels`!)
        explicit_pres_counter = Counter(" ".join(str(x).split()) for x in (fp.get("preserve_labels") or []) if str(x).strip())
        for norm_lbl, req_occ in explicit_pres_counter.items():
            act_occ = _count_label_occurrences_in_texts(norm_lbl, out_texts, out_exact_counter)
            if act_occ < req_occ and norm_lbl not in fig_missing_labels:
                fig_missing_labels.append(norm_lbl)
                missing_labels.append({"figure_id": fid, "missing_label": norm_lbl, "expected_count": req_occ, "actual_count": act_occ})

        # Verify Directed Edges & Directionality!
        expected_dir_edges: list[tuple[str, str]] = []
        if fp.get("edges"):
            for ed in fp["edges"]:
                u_e, v_e = str(ed.get("from")), str(ed.get("to"))
                expected_dir_edges.append((u_e, v_e))
                if ed.get("bidirectional"):
                    expected_dir_edges.append((v_e, u_e))
        elif fev and fev.get("directed_edges"):
            for ed in fev["directed_edges"]:
                u_e, v_e = str(ed.get("from")), str(ed.get("to"))
                if ed.get("directed", True):
                    expected_dir_edges.append((u_e, v_e))
                    if ed.get("bidirectional"):
                        expected_dir_edges.append((v_e, u_e))

        graph_stage = act in {"synthesize_new", "replace_figure"}
        if graph_stage or expected_dir_edges:
            actual_dir_edges = _extract_output_directed_edges(root, cascaded, parent_map, bboxes, world_mats, node_bboxes)
            exp_e_cnt = Counter(expected_dir_edges)
            act_e_cnt = Counter(actual_dir_edges)
            # Compare multiplicities in both directions, including an explicitly empty graph.
            # In imported SVGs the source detector may resolve only a subset of connectors.
            pairs = set(exp_e_cnt)
            if graph_stage:
                pairs.update(act_e_cnt)
            for pair_e in sorted(pairs):
                req_ec = exp_e_cnt[pair_e]
                if act_e_cnt[pair_e] != req_ec:
                    rev_present = act_e_cnt.get((pair_e[1], pair_e[0]), 0) > exp_e_cnt.get((pair_e[1], pair_e[0]), 0)
                    edge_direction_mismatches.append(
                        {
                            "figure_id": fid,
                            "expected_edge": f"{pair_e[0]} -> {pair_e[1]}",
                            "expected_count": req_ec,
                            "actual_count": act_e_cnt.get(pair_e, 0),
                            "reversed_detected": rev_present,
                            "issue": "extra" if act_e_cnt[pair_e] > req_ec else "missing",
                        }
                    )

        # Verify Protected SVG Layers (internal plot traces, bare scientific circles, embedded micrographs)!
        if fev and fev.get("protected_layers") and act == "unify_existing":
            out_by_id = {str(el.get("id")): el for el in root.iter() if el.get("id") and not is_element_effectively_hidden(el, cascaded, parent_map)}
            out_visible_tags = [el for el in root.iter() if el is not root and not is_element_effectively_hidden(el, cascaded, parent_map)]
            for pl in fev["protected_layers"]:
                p_kind = pl.get("kind")
                pid = pl.get("id")
                if p_kind in {"scientific_plot_element", "internal_node_curve"}:
                    target_el = out_by_id.get(str(pid)) if pid else None
                    if target_el is None and not pid:
                        # Match by geometry hash across visible same-tag elements
                        for cand_el in out_visible_tags:
                            if local_tag(cand_el) == pl.get("tag"):
                                gsig = cand_el.get("points") or cand_el.get("d") or f"{cand_el.get('x1')},{cand_el.get('y1')}-{cand_el.get('x2')},{cand_el.get('y2')}"
                                gh = hashlib.sha256(re.sub(r"\s+", " ", str(gsig).strip()).encode("utf-8")).hexdigest()[:16]
                                if gh == pl.get("geom_sha256"):
                                    target_el = cand_el
                                    break
                    if target_el is None:
                        protected_layer_violations.append({"figure_id": fid, "kind": p_kind, "id": pid, "reason": "protected_element_missing"})
                    else:
                        gsig = target_el.get("points") or target_el.get("d") or f"{target_el.get('x1')},{target_el.get('y1')}-{target_el.get('x2')},{target_el.get('y2')}"
                        gh = hashlib.sha256(re.sub(r"\s+", " ", str(gsig).strip()).encode("utf-8")).hexdigest()[:16]
                        act_stroke = normalize_hex_color(cascaded.get(target_el, {}).get("stroke"))
                        if gh != pl.get("geom_sha256") or (pl.get("stroke") and act_stroke != pl.get("stroke")):
                            protected_layer_violations.append(
                                {"figure_id": fid, "kind": p_kind, "id": pid, "expected_stroke": pl.get("stroke"), "actual_stroke": act_stroke, "reason": "protected_plot_mutated"}
                            )
                elif p_kind == "bare_scientific_shape":
                    matched_bare = any(
                        local_tag(cel) == pl.get("tag")
                        and cel in bboxes
                        and abs(bboxes[cel][0] - pl["bbox"][0]) <= 2.0
                        and abs(bboxes[cel][1] - pl["bbox"][1]) <= 2.0
                        for cel in out_visible_tags
                    )
                    if not matched_bare:
                        protected_layer_violations.append({"figure_id": fid, "kind": p_kind, "id": pid, "reason": "bare_scientific_shape_deleted"})
                elif p_kind == "embedded_image":
                    if not any(local_tag(cel) == "image" for cel in out_visible_tags):
                        protected_layer_violations.append({"figure_id": fid, "kind": p_kind, "id": pid, "reason": "embedded_image_deleted"})

        # Orientation & Node Count checks
        node_centers = [
            (0.5 * (nbb[0] + nbb[2]), 0.5 * (nbb[1] + nbb[3]))
            for nbb in node_bboxes.values()
        ]
        expected_ori = fp.get("layout_orientation") or (fev.get("detected_orientation") if fev else None) or brec.get("layout_orientation")
        actual_ori = infer_layout_orientation_from_nodes(
            node_centers,
            default_ori=expected_ori or style_cfg["layout_rules"]["default_orientation"],
        )
        if expected_ori and len(node_centers) >= 2 and actual_ori != expected_ori:
            orientation_mismatches.append({"figure_id": fid, "expected": expected_ori, "actual": actual_ori})

        actual_node_cnt = len(node_elements)
        expected_node_cnt = fp.get("expected_node_count")
        if expected_node_cnt is None and fev and fev.get("node_count") is not None:
            expected_node_cnt = fev["node_count"]
        if expected_node_cnt is None and fp.get("nodes"):
            expected_node_cnt = len(fp["nodes"])

        if expected_node_cnt is not None and act not in {"unify_raster", "hybrid_image_edit"}:
            if actual_node_cnt != int(expected_node_cnt):
                node_count_mismatches.append(
                    {"figure_id": fid, "expected_node_count": int(expected_node_cnt), "actual_node_count": actual_node_cnt}
                )

        has_embedded_raster_panel = act in {"unify_raster", "hybrid_image_edit"} and any(local_tag(e) == "image" for e in root.iter())
        if len(out_texts) == 0 and actual_node_cnt == 0 and not has_embedded_raster_panel:
            deliverable_errors.append(f"{fid}: SVG has no editable vector nodes or text elements")

        # 4. Check fresh decoded PNG preview + rendered slot ink!
        png_report: dict[str, Any] = {"required": bool(fp.get("render_png", True))}
        if fp.get("render_png", True):
            png_report.update(
                _check_png_preview_and_slots(
                    png_path,
                    svg_vb=(vx, vy, vw, vh),
                    slot_bboxes=slot_bboxes_for_png,
                    bg_rgb=bg_rgb,
                )
            )
            if not (png_report.get("exists") and png_report.get("valid") and png_report.get("non_blank")):
                deliverable_errors.append(f"{fid}: invalid or blank PNG preview at {png_path}")
            elif png_report.get("blank_slots"):
                asset_mismatches.append({"figure_id": fid, "reason": "blank_rendered_png_slots", "slots": png_report["blank_slots"]})

        fig_asset_fail = any(
            m.get("figure_id") == fid
            for coll in (asset_mismatches, per_node_asset_mismatches, hidden_or_off_canvas_instances, prohibited_violations, symbol_hash_mismatches, unbound_assets, dangling_symbol_refs)
            for m in coll
        )
        fig_style_fail = any(m.get("figure_id") == fid for coll in (font_drift, palette_drift, stroke_drift) for m in coll)
        fig_edge_fail = any(m.get("figure_id") == fid for coll in (unresolved_edges, edge_direction_mismatches) for m in coll)
        fig_prot_fail = any(m.get("figure_id") == fid for m in protected_layer_violations)

        figure_reports.append(
            {
                "figure_id": fid,
                "action": act,
                "svg_path": str(svg_path),
                "png_path": str(png_path) if fp.get("render_png", True) else None,
                "node_count": actual_node_cnt if (actual_node_cnt > 0 or act not in {"unify_raster", "hybrid_image_edit"}) else None,
                "layout_orientation": actual_ori,
                "text_label_count": len(out_texts),
                "asset_instances": dict(use_counts_by_asset),
                "per_node_assets": {k: dict(v) for k, v in actual_per_node_assets.items()},
                "missing_labels": fig_missing_labels,
                "png_check": png_report,
                "check_statuses": {
                    "asset_placement": "fail" if fig_asset_fail else ("pass" if (use_counts_by_asset or fp.get("required_assets") or fp.get("nodes")) else "unverified"),
                    "style_uniformity": "fail" if fig_style_fail else "pass",
                    "label_preservation": "fail" if fig_missing_labels else ("pass" if (expected_label_multiset or explicit_pres_counter) else "unverified"),
                    "edge_connectivity": "fail" if fig_edge_fail else ("pass" if expected_dir_edges or (graph_stage and fp.get("_explicit_edges")) else "unverified"),
                    "node_count": "unverified" if (expected_node_cnt is None or act in {"unify_raster", "hybrid_image_edit"}) else ("fail" if any(m["figure_id"] == fid for m in node_count_mismatches) else "pass"),
                    "protected_layers": "fail" if fig_prot_fail else ("pass" if (fev and fev.get("protected_layers")) else "unverified"),
                    "deliverable": "pass" if (not fp.get("render_png", True) or (png_report.get("valid") and png_report.get("non_blank"))) else "fail",
                },
            }
        )

    # Validate reusable style_config and asset_stage_mapping files (JSON or YAML)
    style_rel = plan.get("style_config_output") or "style_config.json"
    map_rel = plan.get("asset_mapping_output") or "asset_stage_mapping.json"
    style_path = Path(style_rel) if Path(style_rel).is_absolute() else (output_dir / style_rel)
    map_path = Path(map_rel) if Path(map_rel).is_absolute() else (output_dir / map_rel)

    if not style_path.is_file():
        deliverable_errors.append(f"Missing reusable style configuration at {style_path}")
    else:
        try:
            sc_loaded = _load_json_or_yaml(style_path)
            for req_k in ("palette", "semantic_roles", "typography", "geometry", "connectors", "layout_rules"):
                if not isinstance(sc_loaded, dict) or not isinstance(sc_loaded.get(req_k), dict):
                    deliverable_errors.append(f"{style_path.name} missing required dict key '{req_k}'")
        except Exception as exc:
            deliverable_errors.append(f"{style_path.name} parse failed: {exc}")

    if not map_path.is_file():
        deliverable_errors.append(f"Missing reusable asset-stage mapping at {map_path}")
    else:
        try:
            am_loaded = _load_json_or_yaml(map_path)
            if not isinstance(am_loaded, dict) or not isinstance(am_loaded.get("asset_catalog"), dict) or not isinstance(am_loaded.get("stage_mappings"), list):
                deliverable_errors.append(f"{map_path.name} missing 'asset_catalog' dict or 'stage_mappings' list")
            else:
                stages = am_loaded["stage_mappings"]
                expected_ids = [f["figure_id"] for f in planned_figures]
                if [row.get("figure_id") for row in stages] != expected_ids:
                    deliverable_errors.append("Stage IDs/order in the reusable mapping differ from the approved series.")
                rendered = {row["figure_id"]:row for row in figure_reports}
                for index,row in enumerate(stages,1):
                    fid=row.get("figure_id")
                    report=rendered.get(fid) or {}
                    if row.get("order")!=index:
                        deliverable_errors.append(f"{fid}: incorrect stage index in reusable mapping.")
                    if report.get("node_count") is not None and report["node_count"]!=row.get("node_count"):
                        deliverable_errors.append(f"{fid}: mapped node count differs from the delivered panel.")
                    for key in ("output_svg","output_png"):
                        rel=row.get(key)
                        artifact=report.get(key[7:]+"_path")
                        if artifact and (not rel or (output_dir/rel).resolve()!=Path(artifact).resolve()):
                            deliverable_errors.append(f"{fid}: mapping references wrong {key}.")
                    for aid,count in row.get("placed_asset_counts",{}).items():
                        if count and aid not in am_loaded["asset_catalog"]:
                            deliverable_errors.append(f"{fid}: placed asset {aid} has no reusable definition.")
                if am_loaded.get("style_id") != style_cfg.get("style_id"):
                    deliverable_errors.append("Mapping and approved style have different style_id.")
        except Exception as exc:
            deliverable_errors.append(f"{map_path.name} parse failed: {exc}")

    dim_asset_ok = not (
        asset_mismatches
        or per_node_asset_mismatches
        or hidden_or_off_canvas_instances
        or prohibited_violations
        or symbol_hash_mismatches
        or unbound_assets
        or dangling_symbol_refs
    )
    dim_style_ok = not (font_drift or palette_drift or stroke_drift)
    dim_content_ok = not (
        missing_labels
        or orientation_mismatches
        or node_count_mismatches
        or unresolved_edges
        or edge_direction_mismatches
        or protected_layer_violations
    )
    pair_errors = []
    if "delivery_pairs" in bs:
        from delivery_pairs import verify
        pair_errors=verify(bs["delivery_pairs"],output_dir,style_path,map_path,plan["figures"])
        deliverable_errors.extend(pair_errors)
    dim_deliv_ok = bool(figure_reports) and not deliverable_errors
    passed = dim_asset_ok and dim_style_ok and dim_content_ok and dim_deliv_ok

    return {
        "passed": passed,
        "figure_count_audited": len(figure_reports),
        "dimensions": {
            "asset_accuracy": {
                "passed": dim_asset_ok,
                "status": "pass" if dim_asset_ok else "fail",
                "asset_count_mismatches": asset_mismatches,
                "per_node_asset_mismatches": per_node_asset_mismatches,
                "hidden_or_off_canvas_instances": hidden_or_off_canvas_instances,
                "prohibited_asset_violations": prohibited_violations,
                "symbol_hash_mismatches": symbol_hash_mismatches,
                "unbound_required_assets": unbound_assets,
                "dangling_symbol_refs": dangling_symbol_refs,
            },
            "style_uniformity": {
                "passed": dim_style_ok,
                "status": "pass" if dim_style_ok else "fail",
                "locked_font_family": expected_font,
                "locked_node_stroke_width": expected_node_sw,
                "font_drift": font_drift,
                "palette_drift": palette_drift,
                "stroke_drift": stroke_drift,
            },
            "content_preservation": {
                "passed": dim_content_ok,
                "status": "pass" if dim_content_ok else "fail",
                "missing_labels": missing_labels,
                "orientation_mismatches": orientation_mismatches,
                "node_count_mismatches": node_count_mismatches,
                "unresolved_edges": unresolved_edges,
                "edge_direction_mismatches": edge_direction_mismatches,
                "protected_layer_violations": protected_layer_violations,
            },
            "deliverable_completeness": {
                "passed": dim_deliv_ok,
                "status": "pass" if dim_deliv_ok else "fail",
                "errors": deliverable_errors,
                "build_pair_check": {"available":"delivery_pairs" in bs, "errors":pair_errors},
                "style_config_present": style_path.is_file(),
                "asset_stage_mapping_present": map_path.is_file(),
            },
        },
        "figures": figure_reports,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Audit series SVG/PNG deliverables across all 4 G01 rubric dimensions (v3)")
    ap.add_argument("--plan", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--build-summary", type=Path, default=None)
    ap.add_argument("--report-out", type=Path, default=None)
    ap.add_argument("--strict", action="store_true", help="Exit non-zero on any failed audit gate (default behavior)")
    args = ap.parse_args()

    bs_path = args.build_summary or (args.plan.parent / "build_summary.json")
    rep = audit_series(args.plan, bs_path, args.output)
    if args.report_out:
        atomic_write_json(args.report_out, rep)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if rep["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
