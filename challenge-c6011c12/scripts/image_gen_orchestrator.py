#!/usr/bin/env python3
"""Typed Image-Generation / Editing Job Compiler, CLI/HTTP/Native Adapter & Acceptance Verifier (v3).

Solves P0 #1 from the v3 forensic audit:
1. Compiles structured generation/edit jobs AFTER plan validation and BEFORE final composition, with
   typed real-PNG attachments (`target_panel`, `style_reference`, `canonical_asset`, `edit_mask`) —
   rasterizing `.svg` references and `#symbol:` definitions to temporary PNGs so raster-only tools
   never miss attachments or fail `Path.is_file()`.
2. Keeps unknown topology/node counts as `None` (never fabricating `0` or `1`).
3. Executes CLI or HTTP tools under a shared wall-clock budget, attempt cap, and input-hash cache,
   using tokenized argv (no double-quoting) and unique per-attempt temp paths (never reusing stale
   `{fid}_ai.png` when a new response contains no fresh image bytes!).
4. Supports importing Harness-native image tool candidates through the exact same acceptance gate.
5. Verifies protected regions (plots, scale bars, micrographs), dimension/aspect lock, required slot
   foreground ink, empty guard zones (rejecting extra misplaced objects or corrupted values), and
   registered text-free overlay zones before consuming approved masters (`role_master_artwork` ->
   `<defs>/<symbol>`) or panel edits (`panel_edit_candidate` -> hybrid SVG artwork layer or pure PNG)
   directly into the scored deliverables!
"""
from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
import math
import os
import shlex
import shutil
import subprocess
import time
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable

from contract_guard import atomic_write_json
from svg_geometry_and_css import SVG_NS, XLINK_NS, parse_viewbox, slugify_id


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _normalize_bytes_to_real_png(raw_bytes: bytes, dest_png: Path) -> dict[str, Any] | None:
    """Decode arbitrary image bytes via Pillow and write a fresh normalized RGBA PNG."""
    if not raw_bytes or len(raw_bytes) < 64:
        return None
    try:
        from PIL import Image, ImageStat

        with Image.open(io.BytesIO(raw_bytes)) as im:
            im.load()
            if im.width < 24 or im.height < 24:
                return None
            rgba = im.convert("RGBA")
            rgb = Image.alpha_composite(Image.new("RGBA", rgba.size, "white"), rgba).convert("RGB")
            stat = ImageStat.Stat(rgb)
            max_std = max(stat.stddev) if stat.stddev else 0.0
            dest_png.parent.mkdir(parents=True, exist_ok=True)
            rgba.save(dest_png, format="PNG")
            saved_bytes = dest_png.read_bytes()
            return {
                "path": str(dest_png),
                "width": rgba.width,
                "height": rgba.height,
                "max_stddev": round(max_std, 2),
                "non_blank": max_std > 1.2,
                "sha256": _sha256_bytes(saved_bytes),
            }
    except Exception:
        return None


def prepare_symbol_or_file_as_png(
    source_path: str | None,
    symbol_xml: str | None,
    viewbox_str: str | None,
    dest_png: Path,
    render_svg_fn: Callable[[str, Path, int], dict[str, Any]],
) -> dict[str, Any] | None:
    """Materialize any raster file, `.svg` file, or `<symbol>` XML (`#symbol:` / `builtin://`) into a real PNG."""
    dest_png.parent.mkdir(parents=True, exist_ok=True)
    if source_path and "#symbol:" not in source_path and not source_path.startswith("builtin://"):
        sp = Path(source_path)
        if sp.is_file():
            ext = sp.suffix.lower()
            if ext in {".png", ".jpg", ".jpeg", ".webp"}:
                return _normalize_bytes_to_real_png(sp.read_bytes(), dest_png)
            if ext == ".svg":
                svg_txt = sp.read_text(encoding="utf-8", errors="replace")
                render_svg_fn(svg_txt, dest_png, 192)
                if dest_png.is_file():
                    return _normalize_bytes_to_real_png(dest_png.read_bytes(), dest_png)

    if symbol_xml:
        try:
            sym_el = ET.fromstring(symbol_xml)
        except ET.ParseError:
            wrapped = f'<svg xmlns="{SVG_NS}" xmlns:xlink="{XLINK_NS}">{symbol_xml}</svg>'
            wrapper = ET.fromstring(wrapped)
            sym_el = list(wrapper)[0] if list(wrapper) else wrapper
        vb = sym_el.get("viewBox") or viewbox_str or "0 0 64 64"
        vx, vy, vw, vh = parse_viewbox(vb, 64.0, 64.0)
        standalone_svg = ET.Element(
            f"{{{SVG_NS}}}svg",
            {
                "width": f"{max(64.0, vw * 2.0):g}",
                "height": f"{max(64.0, vh * 2.0):g}",
                "viewBox": f"{vx:g} {vy:g} {vw:g} {vh:g}",
            },
        )
        for ch in list(sym_el):
            standalone_svg.append(copy.deepcopy(ch))
        xml_out = ET.tostring(standalone_svg, encoding="unicode")
        if "xmlns:xlink=" not in xml_out:
            xml_out = xml_out.replace("<svg ", f'<svg xmlns:xlink="{XLINK_NS}" ', 1)
        render_svg_fn(xml_out, dest_png, 192)
        if dest_png.is_file():
            return _normalize_bytes_to_real_png(dest_png.read_bytes(), dest_png)
    return None


def build_edit_mask_png(
    width: int,
    height: int,
    protected_regions: list[dict[str, Any]],
    dest_mask_png: Path,
) -> dict[str, Any]:
    """Create an edit mask PNG (`0` black = protected locked scientific data; `255` white = editable style area)."""
    from PIL import Image, ImageDraw

    w, h = max(1, int(width)), max(1, int(height))
    mask = Image.new("L", (w, h), 255)
    draw = ImageDraw.Draw(mask)
    for reg in protected_regions:
        rx = int(round(float(reg.get("x", 0))))
        ry = int(round(float(reg.get("y", 0))))
        rw = int(round(float(reg.get("width", reg.get("w", 0)))))
        rh = int(round(float(reg.get("height", reg.get("h", 0)))))
        if rw > 0 and rh > 0:
            draw.rectangle([max(0, rx), max(0, ry), min(w - 1, rx + rw - 1), min(h - 1, ry + rh - 1)], fill=0)
    dest_mask_png.parent.mkdir(parents=True, exist_ok=True)
    mask.save(dest_mask_png, format="PNG")
    raw = dest_mask_png.read_bytes()
    return {"path": str(dest_mask_png), "width": w, "height": h, "sha256": _sha256_bytes(raw)}


def compile_validated_image_jobs(
    plan: dict[str, Any],
    full_catalog: dict[str, dict[str, Any]],
    frozen_evidence: dict[str, Any],
    res_manifest: dict[str, Any],
    work_dir: Path,
    render_svg_fn: Callable[[str, Path, int], dict[str, Any]],
    invoke_requested: bool = False,
    native_candidates_present: bool = False,
) -> dict[str, Any]:
    """Compile typed image generation/editing jobs AFTER plan validation and BEFORE composition."""
    att_dir = work_dir / "ig_attachments"
    att_dir.mkdir(parents=True, exist_ok=True)
    style_cfg = plan["style_config"]
    pal = style_cfg["palette"]
    typo = style_cfg["typography"]
    geom = style_cfg["geometry"]
    tools = res_manifest.get("image_gen_tools") or []

    style_anchor = (
        f"Clean flat publication scientific vector aesthetic on {pal['canvas_bg']} background; "
        f"locked palette primary={pal['primary']}, secondary={pal['secondary']}, accent={pal['accent']}, "
        f"neutral_fill={pal['neutral_fill']}; uniform {geom['node_stroke_width']}px rounded strokes "
        f"(rx={geom['corner_radius']}px); font={typo['font_family']}; zero watermark, zero 3D noise."
    )

    # Rasterize style reference(s) once
    style_ref_attachments: list[dict[str, Any]] = []
    ref_fig_raw = (style_cfg.get("source_provenance") or {}).get("reference_figure")
    if isinstance(ref_fig_raw, str) and ref_fig_raw.strip():
        s_att = prepare_symbol_or_file_as_png(ref_fig_raw, None, None, att_dir / "style_ref_01.png", render_svg_fn)
        if s_att:
            style_ref_attachments.append({"role": "style_reference", "name": "style_ref_01.png", **s_att})

    # Pre-rasterize canonical assets (including `.svg` and `#symbol:` definitions!)
    asset_png_map: dict[str, dict[str, Any]] = {}
    for aid, entry in full_catalog.items():
        apng = prepare_symbol_or_file_as_png(
            entry.get("source_path"),
            entry.get("svg_symbol_xml"),
            entry.get("viewBox"),
            att_dir / f"canonical_asset_{slugify_id(aid)}.png",
            render_svg_fn,
        )
        if apng:
            asset_png_map[aid] = {"role": "canonical_asset", "asset_id": aid, "name": f"canonical_asset_{slugify_id(aid)}.png", **apng}

    jobs: list[dict[str, Any]] = []
    ev_figs = (frozen_evidence or {}).get("figures") or {}

    # 1. Optional recurring role-master jobs (ONLY for roles without supplied external artwork that explicitly opt into master generation!)
    regen_roles = plan.get("regenerate_role_masters") or []
    if isinstance(regen_roles, list):
        for role_id in regen_roles:
            rid = str(role_id).strip()
            entry = full_catalog.get(rid)
            if not rid or (entry and entry.get("source_kind") != "builtin_vector" and not plan.get("allow_override_supplied_assets")):
                continue
            job_atts = list(style_ref_attachments)
            if rid in asset_png_map:
                job_atts.append(asset_png_map[rid])
            prompt = (
                f"[ROLE MASTER ICON] Localized, centered, text-free scientific symbol for recurring role '{rid}' "
                f"({(entry or {}).get('scientific_meaning', rid)}). {style_anchor} Use a square transparent canvas, "
                "one complete isolated object, consistent orthographic view and 10% clear margins. "
                "Do not draw text, frames, shadows, measurement marks or additional objects."
            )
            jobs.append(
                {
                    "job_id": f"master_{slugify_id(rid)}",
                    "job_kind": "role_master_artwork",
                    "role_id": rid,
                    "asset_id": rid,
                    "figure_id": None,
                    "text_free_required": True,
                    "expected_node_count": None,
                    "prompt": prompt,
                    "negative_prompt": "text, letters, numbers, labels, axes, borders, cluttered background",
                    "attachments": job_atts,
                }
            )

    # 2. Panel generation / editing jobs for panels requesting model execution or raster style unification
    active_model_path = bool(tools) or invoke_requested or native_candidates_present
    for fp in plan.get("figures", []):
        fid = fp["figure_id"]
        act = fp.get("action")
        wants_panel_job = (
            fp.get("use_image_gen") is True
            or act in {"hybrid_image_edit", "pure_png"}
            or (active_model_path and act == "unify_raster")
        )
        if not wants_panel_job:
            continue

        ev = ev_figs.get(fid, {})
        ori = fp.get("layout_orientation") or ev.get("detected_orientation") or style_cfg["layout_rules"]["default_orientation"]
        # Unknown counts stay `None`!
        exp_nc = fp.get("expected_node_count")
        if exp_nc is None and fp.get("nodes"):
            exp_nc = len(fp["nodes"])

        if act in {"unify_existing","synthesize_new","replace_figure"}:
            # A vector stage can use an imported role master, never an unregistered full-panel bitmap.
            continue
        job_atts = list(style_ref_attachments)
        target_src = fp.get("replacement_source") or fp.get("source_raster") or fp.get("source_svg")
        target_dims: tuple[int, int] | None = None
        if target_src:
            t_att = prepare_symbol_or_file_as_png(target_src, None, None, att_dir / f"target_{slugify_id(fid)}.png", render_svg_fn)
            if t_att:
                job_atts.insert(0, {"role": "target_panel", "figure_id": fid, "name": f"target_{slugify_id(fid)}.png", **t_att})
                target_dims = (int(t_att["width"]), int(t_att["height"]))

        prot_regs = list(fp.get("protected_regions") or [])
        if target_dims and prot_regs:
            m_att = build_edit_mask_png(target_dims[0], target_dims[1], prot_regs, att_dir / f"mask_{slugify_id(fid)}.png")
            job_atts.append({"role": "edit_mask", "figure_id": fid, "name": f"mask_{slugify_id(fid)}.png", **m_att})

        for ra in fp.get("required_assets", []):
            aid = str(ra["asset_id"])
            if int(ra.get("required_count", 1)) > 0 and aid in asset_png_map:
                if not any(a.get("role") == "canonical_asset" and a.get("asset_id") == aid for a in job_atts):
                    job_atts.append(asset_png_map[aid])

        labels = list(fp.get("preserve_labels") or ev.get("exact_label_runs") or [])
        text_free_artwork = act != "pure_png"
        count_str = f"exact node_count={exp_nc}" if exp_nc is not None else "preserve source object count"
        prompt = (
            f"[PANEL EDIT/GEN] Figure '{fid}' ({ori}, {count_str}). {style_anchor} "
            + ("Generate text-free unified background/object artwork keeping registered protected data regions untouched; editable SVG labels and canonical symbols will be overlaid deterministically."
               if text_free_artwork
               else f"Preserve all scientific content and verbatim labels: {', '.join(labels)}.")
        )
        # Pin counts, relations and reserved regions in the actual job, not just in the discovery notes.
        if target_dims:
            prompt += f" Preserve the {target_dims[0]} x {target_dims[1]} source pixel frame."
        if fp.get("nodes") or fp.get("edges"):
            nodes = [(str(n.get("id")),str(n.get("object_type") or n.get("role") or n.get("label") or "")) for n in fp.get("nodes",[])]
            edges = [(str(e.get("from")),str(e.get("to")),bool(e.get("bidirectional",False))) for e in fp.get("edges",[])]
            prompt += f" Topology only, IDs are not visible text. Nodes {nodes}. Directed edges (from, to, bidirectional) {edges}."
        roles=[(a.get("object_type"),a.get("asset_id"),a.get("required_count",1),a.get("node_id")) for a in fp.get("required_assets") or []]
        if roles:
            prompt += f" Final object, canonical asset, count, target node {roles}. Do not add duplicate objects."
        for key,action in (("protected_regions","Keep pixels unchanged"),("empty_guard_zones","Leave clear"),("text_free_zones","No text"),("placement_slots","Leave empty for exact icon overlay")):
            if fp.get(key):
                prompt += f" {action} at {json.dumps(fp[key],ensure_ascii=False)}."
        jobs.append(
            {
                "job_id": f"panel_{slugify_id(fid)}",
                "job_kind": "panel_edit_candidate",
                "figure_id": fid,
                "target_action": act,
                "layout_orientation": ori,
                "expected_node_count": exp_nc,
                "target_dimensions": list(target_dims) if target_dims else None,
                "protected_regions": prot_regs,
                "text_free_zones": list(fp.get("text_free_zones") or []),
                "placement_slots": list(fp.get("placement_slots") or []),
                "empty_guard_zones": list(fp.get("empty_guard_zones") or []),
                "preserve_labels": labels,
                "required_assets": copy.deepcopy(fp.get("required_assets") or []),
                "text_free_required": text_free_artwork,
                "prompt": prompt,
                "negative_prompt": "corrupted data plot, altered scale bar, extra objects, garbled text, watermark",
                "attachments": job_atts,
            }
        )

    manifest = {
        "schema_version": "3.0",
        "selected_image_route": res_manifest.get("selected_image_route", "deterministic_svg_only"),
        "declared_tools": tools,
        "style_anchor": style_anchor,
        "job_count": len(jobs),
        "jobs": jobs,
    }
    atomic_write_json(work_dir / "compiled_image_jobs.json", manifest)
    return manifest


def _compute_region_rmse(img_a_path: Path, img_b_path: Path, region: dict[str, Any]) -> float:
    from PIL import Image

    with Image.open(img_a_path) as ia, Image.open(img_b_path) as ib:
        ra = ia.convert("RGB")
        rb = ib.convert("RGB")
        if ra.size != rb.size:
            rb = rb.resize(ra.size)
        x = max(0, int(round(float(region.get("x", 0)))))
        y = max(0, int(round(float(region.get("y", 0)))))
        w = int(round(float(region.get("width", region.get("w", 0)))))
        h = int(round(float(region.get("height", region.get("h", 0)))))
        x1 = min(ra.width, x + w)
        y1 = min(ra.height, y + h)
        if x1 <= x or y1 <= y:
            return 0.0
        ca = ra.crop((x, y, x1, y1)).tobytes()
        cb = rb.crop((x, y, x1, y1)).tobytes()
        if not ca or len(ca) != len(cb):
            return 255.0
        mse = sum((ca[k] - cb[k]) ** 2 for k in range(len(ca))) / float(len(ca))
        return math.sqrt(mse)


def _region_foreground_ink_ratio(img_path: Path, region: dict[str, Any], bg_rgb: tuple[int, int, int] = (255, 255, 255)) -> float:
    from PIL import Image

    with Image.open(img_path) as im:
        rgba = im.convert("RGBA")
        corners = [
            rgba.getpixel((0, 0)),
            rgba.getpixel((max(0, rgba.width - 1), 0)),
            rgba.getpixel((0, max(0, rgba.height - 1))),
            rgba.getpixel((max(0, rgba.width - 1), max(0, rgba.height - 1))),
        ]
        opaque_light_corners = [
            (c[0], c[1], c[2])
            for c in corners
            if c[3] >= 220 and (0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]) >= 210
        ]
        ref_bgs = [bg_rgb]
        if opaque_light_corners:
            med_c = (
                sorted(c[0] for c in opaque_light_corners)[len(opaque_light_corners) // 2],
                sorted(c[1] for c in opaque_light_corners)[len(opaque_light_corners) // 2],
                sorted(c[2] for c in opaque_light_corners)[len(opaque_light_corners) // 2],
            )
            if med_c not in ref_bgs:
                ref_bgs.append(med_c)
        x = max(0, int(round(float(region.get("x", 0)))))
        y = max(0, int(round(float(region.get("y", 0)))))
        w = int(round(float(region.get("width", region.get("w", 0)))))
        h = int(round(float(region.get("height", region.get("h", 0)))))
        x1 = min(rgba.width, x + w)
        y1 = min(rgba.height, y + h)
        if x1 <= x or y1 <= y:
            return 0.0
        raw = rgba.crop((x, y, x1, y1)).tobytes()
        tot = (x1 - x) * (y1 - y)
        fg = 0
        for i in range(0, len(raw), 4):
            r, g, b, a = raw[i], raw[i + 1], raw[i + 2], raw[i + 3]
            if a >= 32 and min(abs(r - br[0]) + abs(g - br[1]) + abs(b - br[2]) for br in ref_bgs) > 48:
                fg += 1
        return fg / max(1, tot)


def verify_image_candidate(
    job: dict[str, Any],
    cand_png_info: dict[str, Any],
    candidate_meta: dict[str, Any] | None = None,
    bg_rgb: tuple[int, int, int] = (255, 255, 255),
) -> tuple[bool, list[str], dict[str, Any]]:
    """Deterministic acceptance gate for generated/edited role masters and panel candidates."""
    reasons: list[str] = []
    cand_path = Path(cand_png_info["path"])
    if not cand_png_info.get("non_blank"):
        reasons.append("blank_or_uniform_image")

    cmeta = candidate_meta or {}
    if cmeta.get("corrupted_labels") or cmeta.get("altered_scientific_values"):
        reasons.append("candidate_altered_scientific_values_or_labels")
    if job.get("expected_node_count") is not None and cmeta.get("detected_object_count") is not None:
        if int(cmeta["detected_object_count"]) != int(job["expected_node_count"]):
            reasons.append(f"object_count_mismatch(expected={job['expected_node_count']}, actual={cmeta['detected_object_count']})")

    # 1. Dimension / aspect-ratio lock against `target_panel`
    tdims = job.get("target_dimensions")
    if isinstance(tdims, list) and len(tdims) == 2 and tdims[0] > 0 and tdims[1] > 0:
        exp_ar = tdims[0] / float(tdims[1])
        act_ar = cand_png_info["width"] / float(max(1, cand_png_info["height"]))
        if abs(exp_ar - act_ar) > 0.08:
            reasons.append(f"aspect_ratio_drift(expected={exp_ar:.3f}, actual={act_ar:.3f})")
        elif any(job.get(k) for k in ("protected_regions","placement_slots","text_free_zones","empty_guard_zones")):
            if [cand_png_info["width"],cand_png_info["height"]] != tdims:
                reasons.append("registered_pixel_coordinates_require_exact_source_dimensions")

    # 2. Protected scientific data region verification (`protected_regions`)
    target_att = next((a for a in job.get("attachments", []) if a.get("role") == "target_panel"), None)
    prot_metrics: list[dict[str, Any]] = []
    if target_att and Path(target_att["path"]).is_file():
        t_path = Path(target_att["path"])
        for reg in job.get("protected_regions", []):
            rmse = _compute_region_rmse(t_path, cand_path, reg)
            max_tol = float(reg.get("max_rmse", 8.0))
            prot_metrics.append({"region_id": reg.get("id", "protected"), "rmse": round(rmse, 3), "max_rmse": max_tol})
            if rmse > max_tol and not reg.get("allow_source_graft", False):
                reasons.append(f"protected_region_corrupted({reg.get('id', 'plot')}: rmse={rmse:.2f} > {max_tol})")

    # 3. Placement slot ink & empty guard zone verification (catches extra or misplaced objects!)
    for eg in job.get("empty_guard_zones", []):
        ink_r = _region_foreground_ink_ratio(cand_path, eg, bg_rgb=bg_rgb)
        max_ink = float(eg.get("max_ink_ratio", 0.05))
        if ink_r > max_ink:
            reasons.append(f"extra_or_misplaced_object_in_guard_zone({eg.get('id', 'guard')}: ink={ink_r:.3f} > {max_ink})")

    for sl in job.get("placement_slots", []):
        if sl.get("require_model_ink") is True:
            ink_r = _region_foreground_ink_ratio(cand_path, sl, bg_rgb=bg_rgb)
            if ink_r < float(sl.get("min_ink_ratio", 0.02)):
                reasons.append(f"missing_object_ink_in_slot({sl.get('slot_id', 'slot')}: ink={ink_r:.3f})")

    # 4. Text-free zone check when SVG text will overlay
    tf_metrics: list[dict[str, Any]] = []
    for tfz in job.get("text_free_zones", []):
        ink_r = _region_foreground_ink_ratio(cand_path, tfz, bg_rgb=bg_rgb)
        tf_metrics.append({"zone_id": tfz.get("id", "label_zone"), "ink_ratio": round(ink_r, 3)})
        if ink_r > float(tfz.get("max_ink_ratio", 0.04)) and not tfz.get("clear_mask_before_overlay", False):
            reasons.append(f"non_text_free_label_zone({tfz.get('id', 'label_zone')}: ink={ink_r:.3f})")

    details = {
        "protected_region_checks": prot_metrics,
        "text_free_zone_checks": tf_metrics,
    }
    return (len(reasons) == 0), reasons, details


def _build_cli_argv(tool: dict[str, Any], job: dict[str, Any], out_attempt_png: Path) -> list[str]:
    raw_cmd = tool.get("command")
    if isinstance(raw_cmd, list):
        base_tokens = [str(x) for x in raw_cmd]
    else:
        base_tokens = shlex.split(str(raw_cmd), posix=(os.name != "nt"))
        # Strip surrounding quotes on Windows when `shlex(..., posix=False)` keeps quotes
        if os.name == "nt":
            base_tokens = [t[1:-1] if (len(t) >= 2 and t[0] == t[-1] and t[0] in ('"', "'")) else t for t in base_tokens]

    atts = job.get("attachments") or []
    t_panel = next((a["path"] for a in atts if a["role"] == "target_panel"), "")
    s_ref = next((a["path"] for a in atts if a["role"] == "style_reference"), "")
    e_mask = next((a["path"] for a in atts if a["role"] == "edit_mask"), "")
    c_assets = [a["path"] for a in atts if a["role"] == "canonical_asset"]

    placeholders = {
        "{prompt}": job["prompt"],
        "{output}": str(out_attempt_png),
        "{target_panel}": t_panel,
        "{style_reference}": s_ref,
        "{edit_mask}": e_mask,
    }
    used_placeholder = False
    argv: list[str] = []
    for tok in base_tokens:
        replaced = tok
        for pk, pv in placeholders.items():
            if pk in replaced:
                replaced = replaced.replace(pk, pv)
                used_placeholder = True
        argv.append(replaced)

    if not used_placeholder:
        argv.extend(["--prompt", job["prompt"], "--output", str(out_attempt_png)])
        if t_panel:
            argv.extend(["--target-panel", t_panel])
        if s_ref:
            argv.extend(["--style-reference", s_ref])
        if e_mask:
            argv.extend(["--edit-mask", e_mask])
        for ca in c_assets:
            argv.extend(["--canonical-asset", ca])
    else:
        # Even when `{prompt}`/`{output}` placeholders are used, still pass typed attachment flags if the template didn't include them!
        joined_raw = " ".join(base_tokens)
        if t_panel and "{target_panel}" not in joined_raw:
            argv.extend(["--target-panel", t_panel])
        if s_ref and "{style_reference}" not in joined_raw:
            argv.extend(["--style-reference", s_ref])
        if e_mask and "{edit_mask}" not in joined_raw:
            argv.extend(["--edit-mask", e_mask])
        for ca in c_assets:
            argv.extend(["--canonical-asset", ca])
    return argv


def _invoke_http_tool(tool: dict[str, Any], job: dict[str, Any], timeout_sec: float) -> tuple[bytes | None, dict[str, Any]]:
    atts = job.get("attachments") or []
    max_att = (tool.get("accepted_inputs") or {}).get("max_attachments")
    if isinstance(max_att, int) and max_att > 0:
        sent_atts = atts[:max_att]
    else:
        sent_atts = list(atts)

    typed_blobs: list[dict[str, Any]] = []
    for a in sent_atts:
        ap = Path(a["path"])
        if ap.is_file():
            raw_b = ap.read_bytes()
            typed_blobs.append(
                {
                    "role": a["role"],
                    "name": a.get("name") or ap.name,
                    "asset_id": a.get("asset_id"),
                    "figure_id": a.get("figure_id"),
                    "sha256": a.get("sha256") or _sha256_bytes(raw_b),
                    "b64": base64.b64encode(raw_b).decode("ascii"),
                }
            )

    payload_dict = {
        "job_id": job["job_id"],
        "job_kind": job["job_kind"],
        "figure_id": job.get("figure_id"),
        "model": tool.get("model") or "default",
        "prompt": job["prompt"],
        "negative_prompt": job.get("negative_prompt", ""),
        "layout_orientation": job.get("layout_orientation"),
        "expected_node_count": job.get("expected_node_count"),
        "protected_regions": job.get("protected_regions", []),
        "text_free_zones": job.get("text_free_zones", []),
        "attachments": typed_blobs,
        "reference_images_b64": [{"name": b["name"], "role": b["role"], "b64": b["b64"]} for b in typed_blobs],
    }
    body_bytes = json.dumps(payload_dict, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    prov_headers = (tool.get("provider_config") or {}).get("headers")
    if isinstance(prov_headers, dict):
        for hk, hv in prov_headers.items():
            headers[str(hk)] = str(hv)

    req = urllib.request.Request(str(tool["endpoint"]), data=body_bytes, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=max(3.0, timeout_sec)) as resp:
        raw_resp = resp.read()
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if ctype.startswith("image/"):
            return raw_resp, {"http_status": resp.status, "attachments_sent": len(typed_blobs)}
        parsed = json.loads(raw_resp.decode("utf-8", errors="replace"))
        cand_meta = parsed.get("metadata") if isinstance(parsed, dict) and isinstance(parsed.get("metadata"), dict) else {}
        b64_str: str | None = None
        if isinstance(parsed, dict):
            b64_str = parsed.get("b64_json") or parsed.get("image_base64") or parsed.get("image")
            if not b64_str and isinstance(parsed.get("data"), list) and parsed["data"]:
                first = parsed["data"][0]
                if isinstance(first, dict):
                    b64_str = first.get("b64_json") or first.get("image_base64")
        if isinstance(b64_str, str) and b64_str.strip():
            clean_b64 = b64_str.split(";base64,", 1)[-1]
            return base64.b64decode(clean_b64), {"http_status": resp.status, "attachments_sent": len(typed_blobs), "candidate_meta": cand_meta}
        return None, {"http_status": resp.status, "attachments_sent": len(typed_blobs), "error": "no_fresh_image_bytes_in_response"}


def execute_and_verify_image_jobs(
    jobs_manifest: dict[str, Any],
    full_catalog: dict[str, dict[str, Any]],
    work_dir: Path,
    bg_rgb: tuple[int, int, int] = (255, 255, 255),
    max_wall_sec: float = 90.0,
    max_attempts_per_job: int = 2,
    native_candidates_path: Path | None = None,
    invoke_declared_tools: bool = True,
) -> dict[str, Any]:
    """Execute image jobs via CLI/HTTP/native import, verify acceptance, and return approved masters & panel edits."""
    t_start = time.monotonic()
    attempts_dir = work_dir / "ig_attempts"
    cache_dir = work_dir / "ig_cache"
    approved_dir = work_dir / "ig_approved"
    attempts_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    approved_dir.mkdir(parents=True, exist_ok=True)

    native_by_key: dict[str, dict[str, Any]] = {}
    if native_candidates_path and native_candidates_path.is_file():
        nc_obj = json.loads(native_candidates_path.read_text(encoding="utf-8-sig"))
        for item in (nc_obj.get("candidates") or []):
            if isinstance(item, dict):
                k = str(item.get("job_id") or item.get("figure_id") or item.get("role_id") or "")
                if k:
                    native_by_key[k] = item

    tools = [t for t in (jobs_manifest.get("declared_tools") or []) if t.get("transport") in {"cli", "http"}]
    job_records: list[dict[str, Any]] = []
    approved_role_masters: dict[str, dict[str, Any]] = {}
    approved_panel_candidates: dict[str, dict[str, Any]] = {}

    for job in jobs_manifest.get("jobs") or []:
        jid = job["job_id"]
        fid = job.get("figure_id")
        rid = job.get("role_id")
        att_hashes = {a["name"]: a.get("sha256", "") for a in job.get("attachments", [])}
        job_hash = hashlib.sha256(
            json.dumps({"job_kind": job["job_kind"], "prompt": job["prompt"], "att": att_hashes}, sort_keys=True).encode("utf-8")
        ).hexdigest()[:20]

        accepted_info: dict[str, Any] | None = None
        attempt_logs: list[dict[str, Any]] = []

        # Route A: Imported Harness-native tool candidate
        nat_cand = native_by_key.get(jid) or (native_by_key.get(str(fid)) if fid else None) or (native_by_key.get(str(rid)) if rid else None)
        if nat_cand and nat_cand.get("image_path") and Path(str(nat_cand["image_path"])).is_file():
            attempt_png = attempts_dir / f"{jid}_native_{uuid.uuid4().hex[:8]}.png"
            norm_info = _normalize_bytes_to_real_png(Path(str(nat_cand["image_path"])).read_bytes(), attempt_png)
            if norm_info:
                ok, reasons, v_details = verify_image_candidate(job, norm_info, candidate_meta=nat_cand.get("metadata"), bg_rgb=bg_rgb)
                attempt_logs.append(
                    {
                        "tool": nat_cand.get("tool") or "native_harness_import",
                        "transport": "native_harness",
                        "input_hash": job_hash,
                        "output_sha256": norm_info["sha256"],
                        "accepted": ok,
                        "rejection_reasons": reasons,
                        "verification": v_details,
                    }
                )
                if ok:
                    accepted_info = {"tool": nat_cand.get("tool") or "native_harness_import", **norm_info}

        # Route B: Declared CLI or HTTP tools from `environment/resources.yaml`
        if accepted_info is None and invoke_declared_tools and tools:
            for tool in tools:
                if accepted_info is not None:
                    break
                tool_cache_png = cache_dir / f"{slugify_id(tool['name'])}_{job_hash}.png"
                if tool_cache_png.is_file():
                    norm_cached = _normalize_bytes_to_real_png(tool_cache_png.read_bytes(), attempts_dir / f"{jid}_cache.png")
                    if norm_cached:
                        ok, reasons, v_details = verify_image_candidate(job, norm_cached, bg_rgb=bg_rgb)
                        if ok:
                            accepted_info = {"tool": tool["name"], "cached": True, **norm_cached}
                            attempt_logs.append({"tool": tool["name"], "cached": True, "accepted": True, "output_sha256": norm_cached["sha256"]})
                            break

                for att_idx in range(1, max_attempts_per_job + 1):
                    elapsed = time.monotonic() - t_start
                    rem_budget = max_wall_sec - elapsed
                    if rem_budget <= 1.5:
                        attempt_logs.append({"tool": tool["name"], "attempt": att_idx, "accepted": False, "error": "wall_clock_budget_exhausted"})
                        break

                    # Unique per-attempt temp path that NEVER pre-exists (eliminating stale `{fid}_ai.png` reuse!)
                    attempt_raw_out = attempts_dir / f"{jid}_{slugify_id(tool['name'])}_a{att_idx}_{uuid.uuid4().hex[:8]}.png"
                    norm_out = attempts_dir / f"{jid}_{slugify_id(tool['name'])}_a{att_idx}_norm.png"
                    per_call_timeout = min(float(tool.get("timeout_sec", 45)), max(2.0, rem_budget))

                    try:
                        fresh_bytes: bytes | None = None
                        call_meta: dict[str, Any] = {}
                        if tool["transport"] == "cli":
                            argv = _build_cli_argv(tool, job, attempt_raw_out)
                            proc = subprocess.run(argv, capture_output=True, text=True, timeout=per_call_timeout, check=False)
                            call_meta["exit_code"] = proc.returncode
                            call_meta["attachments_sent"] = len(job.get("attachments") or [])
                            if proc.returncode == 0 and attempt_raw_out.is_file() and attempt_raw_out.stat().st_size > 64:
                                fresh_bytes = attempt_raw_out.read_bytes()
                                # Allow CLI fixture to emit optional sidecar `.meta.json` for rich metadata
                                sidecar = Path(str(attempt_raw_out) + ".meta.json")
                                if sidecar.is_file():
                                    call_meta["candidate_meta"] = json.loads(sidecar.read_text(encoding="utf-8"))
                            else:
                                call_meta["error"] = (proc.stderr or "cli_produced_no_fresh_image").strip()[:240]
                        elif tool["transport"] == "http":
                            fresh_bytes, call_meta = _invoke_http_tool(tool, job, per_call_timeout)

                        if not fresh_bytes:
                            attempt_logs.append(
                                {
                                    "tool": tool["name"],
                                    "transport": tool["transport"],
                                    "attempt": att_idx,
                                    "input_hash": job_hash,
                                    "accepted": False,
                                    "rejection_reasons": [call_meta.get("error") or "no_fresh_image_bytes"],
                                    **{k: v for k, v in call_meta.items() if k != "candidate_meta"},
                                }
                            )
                            continue

                        norm_info = _normalize_bytes_to_real_png(fresh_bytes, norm_out)
                        if not norm_info:
                            attempt_logs.append(
                                {
                                    "tool": tool["name"],
                                    "transport": tool["transport"],
                                    "attempt": att_idx,
                                    "input_hash": job_hash,
                                    "accepted": False,
                                    "rejection_reasons": ["invalid_or_corrupt_image_bytes"],
                                }
                            )
                            continue

                        ok, reasons, v_details = verify_image_candidate(
                            job, norm_info, candidate_meta=call_meta.get("candidate_meta"), bg_rgb=bg_rgb
                        )
                        attempt_logs.append(
                            {
                                "tool": tool["name"],
                                "transport": tool["transport"],
                                "attempt": att_idx,
                                "input_hash": job_hash,
                                "output_sha256": norm_info["sha256"],
                                "accepted": ok,
                                "rejection_reasons": reasons,
                                "verification": v_details,
                                "attachments_sent": call_meta.get("attachments_sent", 0),
                            }
                        )
                        if ok:
                            shutil.copy2(norm_out, tool_cache_png)
                            accepted_info = {"tool": tool["name"], **norm_info}
                            break
                    except Exception as exc:
                        attempt_logs.append(
                            {
                                "tool": tool["name"],
                                "transport": tool["transport"],
                                "attempt": att_idx,
                                "input_hash": job_hash,
                                "accepted": False,
                                "rejection_reasons": [f"invocation_exception: {exc}"],
                            }
                        )
                    finally:
                        if attempt_raw_out.exists():
                            try:
                                attempt_raw_out.unlink()
                            except OSError:
                                pass

        consumed_by_layer: str | None = None
        final_approved_path: str | None = None
        if accepted_info is not None:
            dest_ap = approved_dir / f"{jid}_approved.png"
            shutil.copy2(accepted_info["path"], dest_ap)
            final_approved_path = str(dest_ap)
            raw_ap = dest_ap.read_bytes()
            b64_ap = base64.b64encode(raw_ap).decode("ascii")
            w_ap, h_ap = accepted_info["width"], accepted_info["height"]

            if job["job_kind"] == "role_master_artwork" and rid:
                sym_id = f"asset-{slugify_id(rid)}"
                vb = f"0 0 {w_ap} {h_ap}"
                uri = f"data:image/png;base64,{b64_ap}"
                sym_el = ET.Element(f"{{{SVG_NS}}}symbol", {"id": sym_id, "viewBox": vb, "preserveAspectRatio": "xMidYMid meet"})
                ET.SubElement(
                    sym_el,
                    f"{{{SVG_NS}}}image",
                    {
                        "x": "0",
                        "y": "0",
                        "width": str(w_ap),
                        "height": str(h_ap),
                        "href": uri,
                        f"{{{XLINK_NS}}}href": uri,
                        "preserveAspectRatio": "xMidYMid meet",
                    },
                )
                xml_str = ET.tostring(sym_el, encoding="unicode")
                from style_and_asset_extractor import _canonical_symbol_hash
                definition_hash = _canonical_symbol_hash(xml_str)
                full_catalog[rid] = {
                    "asset_id": rid,
                    "symbol_id": sym_id,
                    "source_kind": "verified_generated_master",
                    "source_path": final_approved_path,
                    "viewBox": vb,
                    "preserveAspectRatio": "xMidYMid meet",
                    "scientific_meaning": (full_catalog.get(rid) or {}).get("scientific_meaning", f"Verified generated master for {rid}"),
                    "aliases": sorted(set(((full_catalog.get(rid) or {}).get("aliases") or []) + [rid])),
                    "color_mode": "preserve_intrinsic",
                    "definition_sha256": definition_hash,
                    "image_sha256": accepted_info["sha256"],
                    "generated_by_tool": accepted_info["tool"],
                    "svg_symbol_xml": xml_str,
                }
                consumed_by_layer = "svg_defs_symbol_master"
                approved_role_masters[rid] = {
                    "role_id": rid,
                    "symbol_id": sym_id,
                    "definition_sha256": definition_hash,
                    "approved_png": final_approved_path,
                    "sha256": accepted_info["sha256"],
                    "tool": accepted_info["tool"],
                    "consumed_by_layer": consumed_by_layer,
                }
            elif job["job_kind"] == "panel_edit_candidate" and fid:
                # If any protected_regions specify `allow_source_graft: True`, restore exact source pixels over protected ROIs!
                target_att = next((a for a in job.get("attachments", []) if a.get("role") == "target_panel"), None)
                if target_att and Path(target_att["path"]).is_file() and job.get("protected_regions"):
                    from PIL import Image

                    with Image.open(target_att["path"]) as tim, Image.open(dest_ap) as cim:
                        t_rgba = tim.convert("RGBA")
                        c_rgba = cim.convert("RGBA")
                        if c_rgba.size != t_rgba.size:
                            c_rgba = c_rgba.resize(t_rgba.size)
                        for reg in job["protected_regions"]:
                            rx = max(0, int(round(float(reg.get("x", 0)))))
                            ry = max(0, int(round(float(reg.get("y", 0)))))
                            rw = int(round(float(reg.get("width", reg.get("w", 0)))))
                            rh = int(round(float(reg.get("height", reg.get("h", 0)))))
                            x1, y1 = min(t_rgba.width, rx + rw), min(t_rgba.height, ry + rh)
                            if x1 > rx and y1 > ry:
                                patch_crop = t_rgba.crop((rx, ry, x1, y1))
                                c_rgba.paste(patch_crop, (rx, ry))
                        c_rgba.save(dest_ap, format="PNG")
                        accepted_info["sha256"] = _sha256_file(dest_ap)
                        accepted_info["width"], accepted_info["height"] = c_rgba.size

                consumed_by_layer = "pure_png_deliverable" if job.get("target_action") == "pure_png" else "hybrid_svg_verified_artwork_layer"
                approved_panel_candidates[fid] = {
                    "figure_id": fid,
                    "approved_png": final_approved_path,
                    "width": accepted_info["width"],
                    "height": accepted_info["height"],
                    "sha256": accepted_info["sha256"],
                    "tool": accepted_info["tool"],
                    "text_free_zones": job.get("text_free_zones", []),
                    "protected_regions": job.get("protected_regions", []),
                    "placement_slots": job.get("placement_slots", []),
                    "consumed_by_layer": consumed_by_layer,
                }

        job_records.append(
            {
                "job_id": jid,
                "job_kind": job["job_kind"],
                "figure_id": fid,
                "role_id": rid,
                "input_hash": job_hash,
                "accepted": accepted_info is not None,
                "approved_path": final_approved_path,
                "consumed_by_layer": consumed_by_layer,
                "attempts": attempt_logs,
            }
        )

    report = {
        "schema_version": "3.0",
        "elapsed_sec": round(time.monotonic() - t_start, 3),
        "jobs_total": len(job_records),
        "jobs_accepted": sum(1 for r in job_records if r["accepted"]),
        "approved_role_masters": approved_role_masters,
        "approved_panel_candidates": approved_panel_candidates,
        "invocations": job_records,
    }
    atomic_write_json(work_dir / "image_gen_results.json", report)
    return report
