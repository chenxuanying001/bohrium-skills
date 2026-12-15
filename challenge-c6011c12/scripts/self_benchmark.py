#!/usr/bin/env python3
"""End-to-End Synthetic Verification & Ablation Suite for `sci-figure-series-unifier` (v3, 10 Cases).

Dynamically builds 10 multi-figure scientific test cases in a temporary (or external scratch) directory:
- Cases 1–5: Legacy CSS overrides, `<tspan>` formulas, PNG reference mining, vertical/horizontal synthesis,
  follow-up stage reuse, closed JSON Schema checkpointing, incremental add/replace discovery, `<symbol>/<use>`
  PNG pixel verification, and `field_map` contract projection.
- Case 6: Declared image-generation/editing deliverable & rejection E2E (hybrid raster + editable SVG with
  text-free zone clearing, protected Raman plot ROI verification, corrupted edit rejection, stale-file trap).
- Case 7: Independent source-vs-output auditor attack matrix (explicit per-node 3/1 + 0 prohibition, swapped
  per-node assets, ancestor-hidden icon, duplicate `350 °C` label deficit, reversed directed edge).
- Case 8: Cross-directory continuation (`configs/*.yaml` + paired `.svg`/`.png`), middle-stage replacement,
  4th-stage addition, and 3-level style/binding scope preservation.
- Case 9: SVG geometry/CSS cascade/`url('#Clip-A')`/3:1 `<symbol>` aspect ratio, vertical-on-wide orientation
  voting, `edge_baseline` plot curve preservation, and self-loop / reciprocal / skipped-node bypass routing.
- Case 10: Recursive closed `$ref`/`oneOf`/nullable contract projection, count-first `preview_count`, spaces
  in artifact paths, implicit PNG collision guarding, and audit-gated status blocking.

Never writes binary files inside the Skill package directory.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from contract_guard import finalize_result, init_checkpoint, inspect_case_contract, project_deliverables_to_contract
from series_consistency_auditor import audit_series
from style_and_asset_extractor import discover_and_extract, local_tag, validate_and_patch_plan
from svg_geometry_and_css import compute_cascaded_styles, compute_world_geometry, parse_numeric_px
from svg_series_unifier import execute_series_build, render_svg_to_png


def _count_raw_svg_font_and_color_drift(svg_paths: list[Path], target_font: str, allowed_hex: set[str]) -> dict[str, int]:
    fonts: set[str] = set()
    off_palette = 0
    for p in svg_paths:
        root = ET.parse(p).getroot()
        cascaded, _ = compute_cascaded_styles(root)
        for el in root.iter():
            tag = local_tag(el)
            eff = cascaded.get(el, {})
            if tag in {"text", "tspan"} and eff.get("font-family"):
                ff = eff["font-family"].strip()
                if ff != target_font:
                    fonts.add(ff)
            if tag in {"rect", "circle", "ellipse", "polygon"}:
                f = (eff.get("fill") or "").upper()
                if f.startswith("#") and len(f) == 7 and f not in allowed_hex and f != "#FFFFFF":
                    off_palette += 1
    return {"drifted_fonts": len(fonts), "off_palette_shapes": off_palette}


def run_case_1_horizontal_catalysis(base_dir: Path) -> dict[str, Any]:
    cdir = base_dir / "case1_catalysis"
    in_dir, work_dir, out_dir = cdir / "input", cdir / "work", cdir / "output"
    (in_dir / "assets").mkdir(parents=True, exist_ok=True)

    # Reference SVG defining clean navy/teal/amber scientific theme
    (in_dir / "reference_style.svg").write_text(
        """<svg xmlns="http://www.w3.org/2000/svg" width="480" height="180" viewBox="0 0 480 180">
  <rect width="480" height="180" fill="#FFFFFF"/>
  <rect x="30" y="50" width="160" height="72" rx="8" fill="#EBF3FA" stroke="#1B4F72" stroke-width="2"/>
  <rect x="260" y="50" width="160" height="72" rx="8" fill="#E8F6F3" stroke="#117A65" stroke-width="2"/>
  <circle cx="225" cy="86" r="10" fill="#FEF5E7" stroke="#B9770E" stroke-width="2"/>
  <text x="45" y="30" font-family="Arial, Helvetica, sans-serif" font-size="16" font-weight="700" fill="#0F172A">Reference Theme</text>
  <text x="110" y="92" font-family="Arial, Helvetica, sans-serif" font-size="12.5" fill="#0F172A">Stage Node</text>
</svg>""",
        encoding="utf-8",
    )

    # 3 External SVG Assets
    (in_dir / "assets" / "fe_catalyst.svg").write_text(
        """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40">
  <circle cx="20" cy="20" r="15" fill="#D6EAF8" stroke="#1B4F72" stroke-width="2.2"/>
  <circle cx="14" cy="15" r="3" fill="#B9770E"/>
  <circle cx="26" cy="17" r="2.8" fill="#B9770E"/>
  <circle cx="20" cy="26" r="3" fill="#117A65"/>
</svg>""",
        encoding="utf-8",
    )
    (in_dir / "assets" / "co2_substrate.svg").write_text(
        """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40">
  <line x1="8" y1="20" x2="32" y2="20" stroke="#117A65" stroke-width="3"/>
  <circle cx="9" cy="20" r="5.5" fill="#E74C3C" stroke="#922B21" stroke-width="1.5"/>
  <circle cx="20" cy="20" r="6.5" fill="#566573" stroke="#1C2833" stroke-width="1.5"/>
  <circle cx="31" cy="20" r="5.5" fill="#E74C3C" stroke="#922B21" stroke-width="1.5"/>
</svg>""",
        encoding="utf-8",
    )
    (in_dir / "assets" / "ch3oh_product.svg").write_text(
        """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40">
  <polygon points="20,5 34,15 29,33 11,33 6,15" fill="#D1F2EB" stroke="#117A65" stroke-width="2.2"/>
  <circle cx="20" cy="20" r="5" fill="#1B4F72"/>
</svg>""",
        encoding="utf-8",
    )

    # 3 Heterogeneous Legacy Horizontal SVGs (mixed fonts, ugly CSS overrides, manual triangle arrowheads, formulas)
    (in_dir / "stage1.svg").write_text(
        """<svg xmlns="http://www.w3.org/2000/svg" width="680" height="220" viewBox="0 0 680 220">
  <style>.ugly1 { fill: #FF00FF; stroke: #880000; stroke-width: 4.5px; font-family: "Comic Sans MS"; }</style>
  <rect width="680" height="220" fill="#FFFBE6"/>
  <text x="28" y="30" class="ugly1" font-size="18">Stage 1: Reactant Co-Adsorption (350 °C)</text>
  <g id="s1_n1" data-object-type="co2_substrate">
    <rect x="30" y="70" width="170" height="92" class="ugly1"/>
    <text x="115" y="142" text-anchor="middle" style="font-family: Times New Roman; font-size: 13px;">CO<tspan dy="3" font-size="9">2</tspan><tspan dy="-3"> + 3H</tspan><tspan dy="3" font-size="9">2</tspan><tspan dy="-3"> Feed</tspan></text>
  </g>
  <line x1="202" y1="116" x2="250" y2="116" stroke="#FF0000" stroke-width="4"/>
  <polygon points="250,111 260,116 250,121" fill="#FF0000"/>
  <g id="s1_n2" data-object-type="fe_catalyst">
    <rect x="262" y="70" width="180" height="92" fill="#CCFF00" stroke="#0000FF" stroke-width="3.5"/>
    <circle cx="352" cy="96" r="10" fill="#999999"/>
    <text x="352" y="142" text-anchor="middle" font-family="Courier New" font-size="13">α-Fe₂O₃ Active Bed</text>
  </g>
  <line x1="444" y1="116" x2="492" y2="116" stroke="#FF0000" stroke-width="4"/>
  <polygon points="492,111 502,116 492,121" fill="#FF0000"/>
  <g id="s1_n3" data-object-type="intermediate">
    <rect x="504" y="70" width="150" height="92" fill="#FFCCCC" stroke="#333333" stroke-width="1"/>
    <text x="579" y="142" text-anchor="middle" font-family="Georgia" font-size="13">Chemisorbed *CO₂</text>
  </g>
</svg>""",
        encoding="utf-8",
    )

    (in_dir / "stage2.svg").write_text(
        """<svg xmlns="http://www.w3.org/2000/svg" width="680" height="220" viewBox="0 0 680 220">
  <rect width="680" height="220" fill="#F0FFF0"/>
  <text x="28" y="30" font-family="Impact" font-size="17" fill="#660066">Stage 2: Formate Pathway Activation</text>
  <g id="s2_n1" data-object-type="fe_catalyst">
    <rect x="30" y="70" width="175" height="92" fill="#FFE4E1" stroke="#FF4500" stroke-width="4"/>
    <text x="117" y="142" text-anchor="middle" font-family="Times New Roman" font-size="14">H₂ Dissociation Site</text>
  </g>
  <line x1="207" y1="116" x2="258" y2="116" stroke="#008000" stroke-width="3.5"/>
  <g id="s2_n2" data-object-type="intermediate">
    <rect x="262" y="70" width="180" height="92" fill="#E0FFFF" stroke="#008B8B" stroke-width="1"/>
    <text x="352" y="142" text-anchor="middle" font-family="Comic Sans MS" font-size="12">*HCOO⁻ Intermediate</text>
  </g>
  <line x1="444" y1="116" x2="498" y2="116" stroke="#008000" stroke-width="3.5"/>
  <g id="s2_n3" data-object-type="condition">
    <rect x="504" y="70" width="152" height="92" fill="#FFFACD" stroke="#DAA520" stroke-width="5"/>
    <text x="580" y="142" text-anchor="middle" font-family="Verdana" font-size="12">ΔG = -0.84 eV</text>
  </g>
</svg>""",
        encoding="utf-8",
    )

    (in_dir / "stage3.svg").write_text(
        """<svg xmlns="http://www.w3.org/2000/svg" width="680" height="220" viewBox="0 0 680 220">
  <rect width="680" height="220" fill="#FFFFFF"/>
  <text x="28" y="30" font-family="Courier New" font-size="17">Stage 3: Selective Methanol Desorption</text>
  <g id="s3_n1" data-object-type="fe_catalyst">
    <rect x="30" y="70" width="175" height="92" fill="#E6E6FA" stroke="#4B0082" stroke-width="3"/>
    <text x="117" y="142" text-anchor="middle" font-family="Courier New" font-size="12">*OCH₃ Hydrogenation</text>
  </g>
  <line x1="207" y1="116" x2="258" y2="116" stroke="#4B0082" stroke-width="1"/>
  <g id="s3_n2" data-object-type="ch3oh_product">
    <rect x="262" y="70" width="180" height="92" fill="#98FB98" stroke="#006400" stroke-width="4"/>
    <text x="352" y="142" text-anchor="middle" font-family="Times New Roman" font-size="13">CH₃OH Selectivity 94.2%</text>
  </g>
  <line x1="444" y1="116" x2="498" y2="116" stroke="#4B0082" stroke-width="1"/>
  <g id="s3_n3" data-object-type="module">
    <rect x="504" y="70" width="152" height="92" fill="#FFDAB9" stroke="#8B4513" stroke-width="2.8"/>
    <text x="580" y="142" text-anchor="middle" font-family="Serif" font-size="13">Clean Surface Reset</text>
  </g>
</svg>""",
        encoding="utf-8",
    )

    case_payload = {
        "case_id": "case-bench-01",
        "reference_figure": "reference_style.svg",
        "assets": [
            {"asset_id": "fe_catalyst", "path": "assets/fe_catalyst.svg", "object_type": "fe_catalyst", "scientific_meaning": "α-Fe2O3 nanoparticle catalyst"},
            {"asset_id": "co2_substrate", "path": "assets/co2_substrate.svg", "object_type": "co2_substrate", "scientific_meaning": "CO2 reactant molecule"},
            {"asset_id": "ch3oh_product", "path": "assets/ch3oh_product.svg", "object_type": "ch3oh_product", "scientific_meaning": "CH3OH product molecule"},
        ],
        "figures": [
            {
                "figure_id": "stage1",
                "source_svg": "stage1.svg",
                "output_svg": "figures/stage1_unified.svg",
                "output_png": "figures/stage1_unified.png",
                "required_assets": [
                    {"object_type": "co2_substrate", "asset_id": "co2_substrate", "required_count": 2},
                    {"object_type": "fe_catalyst", "asset_id": "fe_catalyst", "required_count": 3},
                ],
            },
            {
                "figure_id": "stage2",
                "source_svg": "stage2.svg",
                "output_svg": "figures/stage2_unified.svg",
                "output_png": "figures/stage2_unified.png",
                "required_assets": [
                    {"object_type": "fe_catalyst", "asset_id": "fe_catalyst", "required_count": 3},
                ],
            },
            {
                "figure_id": "stage3",
                "source_svg": "stage3.svg",
                "output_svg": "figures/stage3_unified.svg",
                "output_png": "figures/stage3_unified.png",
                "required_assets": [
                    {"object_type": "fe_catalyst", "asset_id": "fe_catalyst", "required_count": 3},
                    {"object_type": "ch3oh_product", "asset_id": "ch3oh_product", "required_count": 2},
                ],
            },
        ],
    }
    case_path = in_dir / "case.json"
    case_path.write_text(json.dumps(case_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    t0 = time.perf_counter()
    ext = discover_and_extract(case_path, work_dir, out_dir)
    bs = execute_series_build(work_dir / "series_plan.json", out_dir, work_dir)
    aud = audit_series(work_dir / "series_plan.json", work_dir / "build_summary.json", out_dir)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    baseline_drift = _count_raw_svg_font_and_color_drift(
        [in_dir / "stage1.svg", in_dir / "stage2.svg", in_dir / "stage3.svg"],
        ext["style_config"]["typography"]["font_family"],
        {"#1B4F72", "#117A65", "#B9770E"},
    )
    return {
        "case": "case-bench-01",
        "passed": aud["passed"],
        "elapsed_ms": elapsed_ms,
        "baseline_drifted_fonts": baseline_drift["drifted_fonts"],
        "baseline_off_palette_shapes": baseline_drift["off_palette_shapes"],
        "unified_font_drift": len(aud["dimensions"]["style_uniformity"]["font_drift"]),
        "unified_palette_drift": len(aud["dimensions"]["style_uniformity"]["palette_drift"]),
        "missing_labels": len(aud["dimensions"]["content_preservation"]["missing_labels"]),
        "total_labels_preserved": sum(f["text_label_count"] for f in aud["figures"]),
        "orientations": [f["layout_orientation"] for f in aud["figures"]],
        "node_counts": [f["node_count"] for f in aud["figures"]],
        "asset_instances": [f["asset_instances"] for f in aud["figures"]],
    }


def run_case_2_vertical_pathway_plus_new_stage(base_dir: Path) -> dict[str, Any]:
    from PIL import Image, ImageDraw

    cdir = base_dir / "case2_vertical_pathway"
    in_dir, work_dir, out_dir = cdir / "input", cdir / "work", cdir / "output"
    (in_dir / "assets").mkdir(parents=True, exist_ok=True)

    # Create a raster reference PNG + raster asset PNG
    ref_im = Image.new("RGB", (240, 180), (255, 255, 255))
    rdraw = ImageDraw.Draw(ref_im)
    rdraw.rectangle([20, 20, 110, 150], fill=(30, 88, 152))
    rdraw.rectangle([130, 20, 210, 90], fill=(16, 138, 118))
    rdraw.rectangle([130, 100, 210, 155], fill=(212, 116, 20))
    ref_im.save(in_dir / "ref_palette.png")

    rec_im = Image.new("RGBA", (48, 48), (0, 0, 0, 0))
    idraw = ImageDraw.Draw(rec_im)
    idraw.ellipse([6, 6, 42, 42], fill=(219, 234, 254, 255), outline=(30, 88, 152, 255), width=3)
    idraw.ellipse([17, 17, 31, 31], fill=(212, 116, 20, 255))
    rec_im.save(in_dir / "assets" / "receptor_png.png")

    (in_dir / "assets" / "kinase_svg.svg").write_text(
        """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 44 44">
  <rect x="6" y="6" width="32" height="32" rx="10" fill="#D1FAE5" stroke="#0F766E" stroke-width="2.2"/>
  <text x="22" y="27" text-anchor="middle" font-size="14" font-weight="700" fill="#0F766E">P</text>
</svg>""",
        encoding="utf-8",
    )

    # Two existing VERTICAL (top-to-bottom) figures
    for idx, (title, n1, n2, n3) in enumerate(
        [
            ("Panel A: Ligand Engagement", "EGF Ligand (10 ng/mL)", "EGFR Dimerization", "Tyr1068 Autophosphorylation"),
            ("Panel B: Cytosolic Cascade", "GRB2-SOS Recruitment", "RAS-GTP Activation", "RAF / MEK1/2 Dual Kinase"),
        ],
        start=1,
    ):
        (in_dir / f"panel_{idx}.svg").write_text(
            f"""<svg xmlns="http://www.w3.org/2000/svg" width="360" height="500" viewBox="0 0 360 500">
  <rect width="360" height="500" fill="#FAFAFA"/>
  <text x="24" y="30" font-family="Times" font-size="16">{title}</text>
  <g id="p{idx}_1" data-object-type="receptor_png"><rect x="70" y="65" width="220" height="86" fill="#FFDEAD" stroke="#8B0000" stroke-width="3"/><text x="180" y="132" text-anchor="middle" font-family="Times" font-size="13">{n1}</text></g>
  <line x1="180" y1="153" x2="180" y2="200" stroke="#8B0000" stroke-width="3"/>
  <g id="p{idx}_2" data-object-type="kinase_svg"><rect x="70" y="204" width="220" height="86" fill="#E0FFFF" stroke="#00008B" stroke-width="1.2"/><text x="180" y="271" text-anchor="middle" font-family="Arial" font-size="13">{n2}</text></g>
  <line x1="180" y1="292" x2="180" y2="339" stroke="#00008B" stroke-width="1.2"/>
  <g id="p{idx}_3" data-object-type="kinase_svg"><rect x="70" y="343" width="220" height="86" fill="#F5EEF8" stroke="#4A235A" stroke-width="4"/><text x="180" y="410" text-anchor="middle" font-family="Courier" font-size="13">{n3}</text></g>
</svg>""",
            encoding="utf-8",
        )

    case_payload = {
        "case_id": "case-bench-02",
        "reference_figure": "ref_palette.png",
        "assets": [
            {"asset_id": "receptor_png", "path": "assets/receptor_png.png", "object_type": "receptor_png"},
            {"asset_id": "kinase_svg", "path": "assets/kinase_svg.svg", "object_type": "kinase_svg"},
        ],
        "figures": [
            {
                "figure_id": "panel_a",
                "source_svg": "panel_1.svg",
                "output_svg": "figures/panel_a.svg",
                "output_png": "figures/panel_a.png",
                "required_assets": [{"object_type": "receptor_png", "asset_id": "receptor_png", "required_count": 2}],
            },
            {
                "figure_id": "panel_b",
                "source_svg": "panel_2.svg",
                "output_svg": "figures/panel_b.svg",
                "output_png": "figures/panel_b.png",
                "required_assets": [{"object_type": "kinase_svg", "asset_id": "kinase_svg", "required_count": 2}],
            },
            {
                "figure_id": "panel_c_added",
                "action": "synthesize_new",
                "title": "Panel C: Nuclear Translocation & Readout",
                "output_svg": "figures/panel_c.svg",
                "output_png": "figures/panel_c.png",
                "nodes": [
                    {"id": "c1", "label": "p-ERK1/2 Nuclear Import", "sublabel": "k_in = 0.42 min⁻¹", "object_type": "kinase_svg", "asset_id": "kinase_svg", "asset_count": 1},
                    {"id": "c2", "label": "ELK1 Phosphorylation", "sublabel": "Ser383 Activation", "object_type": "kinase_svg", "asset_id": "kinase_svg", "asset_count": 1},
                    {"id": "c3", "label": "c-Fos mRNA Transcription", "sublabel": "Fold Change 4.8×", "object_type": "receptor_png", "asset_id": "receptor_png", "asset_count": 1},
                ],
                "required_assets": [
                    {"object_type": "kinase_svg", "asset_id": "kinase_svg", "required_count": 2},
                    {"object_type": "receptor_png", "asset_id": "receptor_png", "required_count": 1},
                ],
            },
        ],
    }
    case_path = in_dir / "case.json"
    case_path.write_text(json.dumps(case_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    t0 = time.perf_counter()
    discover_and_extract(case_path, work_dir, out_dir)
    execute_series_build(work_dir / "series_plan.json", out_dir, work_dir)
    aud = audit_series(work_dir / "series_plan.json", work_dir / "build_summary.json", out_dir)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    inherited_vert = len(aud["figures"]) == 3 and aud["figures"][2]["layout_orientation"] == "vertical"
    return {
        "case": "case-bench-02",
        "passed": aud["passed"] and inherited_vert,
        "elapsed_ms": elapsed_ms,
        "orientations": [f["layout_orientation"] for f in aud["figures"]],
        "inherited_vertical_on_new_stage": inherited_vert,
        "node_counts": [f["node_count"] for f in aud["figures"]],
        "png_dimensions": [(f["png_check"]["width"], f["png_check"]["height"]) for f in aud["figures"]],
    }


def run_case_3_replace_and_config_reuse(base_dir: Path) -> dict[str, Any]:
    cdir = base_dir / "case3_replace_and_reuse"
    in_dir, work_dir, out_dir = cdir / "input", cdir / "work", cdir / "output"
    in_dir.mkdir(parents=True, exist_ok=True)

    for idx, (title, l1, l2) in enumerate(
        [
            ("Fig 1: Pristine Electrolyte Solvation", "1.0 M LiPF₆ in EC/DMC", "Graphite Anode (0.05 V)"),
            ("Fig 2: Old Draft to Replace", "Draft Node 1", "Draft Node 2"),
            ("Fig 3: Reversible Li⁺ Intercalation", "Desolvation Barrier 0.51 eV", "LiC₆ Stage-I Formation"),
        ],
        start=1,
    ):
        (in_dir / f"fig{idx}.svg").write_text(
            f"""<svg xmlns="http://www.w3.org/2000/svg" width="520" height="200" viewBox="0 0 520 200">
  <rect width="520" height="200" fill="#FFFFFF"/>
  <text x="24" y="28" font-family="Georgia" font-size="15">{title}</text>
  <g id="f{idx}_1" data-object-type="ion"><rect x="30" y="64" width="190" height="84" fill="#FFF0F5" stroke="#C71585" stroke-width="3"/><text x="125" y="130" text-anchor="middle" font-family="Georgia" font-size="12.5">{l1}</text></g>
  <line x1="222" y1="106" x2="288" y2="106" stroke="#C71585" stroke-width="3"/>
  <g id="f{idx}_2" data-object-type="electrode"><rect x="292" y="64" width="195" height="84" fill="#F0F8FF" stroke="#4682B4" stroke-width="1"/><text x="389" y="130" text-anchor="middle" font-family="Courier" font-size="12.5">{l2}</text></g>
</svg>""",
            encoding="utf-8",
        )

    case_payload = {
        "case_id": "case-bench-03",
        "style_rules": {
            "palette": {"primary": "#1E3A8A", "secondary": "#0F766E", "accent": "#D97706"},
            "typography": {"font_family": "Arial, Helvetica, sans-serif", "node_label_size": 12.5},
            "geometry": {"stroke_width": 2.0, "corner_radius": 10.0},
        },
        "figures": [
            {
                "figure_id": "fig1",
                "source_svg": "fig1.svg",
                "output_svg": "figures/fig1.svg",
                "output_png": "figures/fig1.png",
                "required_assets": [
                    {"object_type": "ion", "asset_id": "ion", "required_count": 2},
                    {"object_type": "electrode", "asset_id": "electrode", "required_count": 1},
                ],
            },
            {
                "figure_id": "fig2_replaced",
                "action": "replace_figure",
                "source_svg": "fig2.svg",
                "title": "Fig 2: LiF-Rich SEI Interphase Construction",
                "output_svg": "figures/fig2.svg",
                "output_png": "figures/fig2.png",
                "nodes": [
                    {"id": "r1", "label": "FEC Reduction (1.15 V)", "object_type": "ion", "asset_id": "ion", "asset_count": 2},
                    {"id": "r2", "label": "Inner LiF Nanodomains", "object_type": "electrode", "asset_id": "electrode", "asset_count": 1},
                    {"id": "r3", "label": "Fast Li⁺ Hopping Channel", "object_type": "ion", "asset_id": "ion", "asset_count": 2},
                ],
                "required_assets": [
                    {"object_type": "ion", "asset_id": "ion", "required_count": 4},
                    {"object_type": "electrode", "asset_id": "electrode", "required_count": 1},
                ],
            },
            {
                "figure_id": "fig3",
                "source_svg": "fig3.svg",
                "output_svg": "figures/fig3.svg",
                "output_png": "figures/fig3.png",
                "required_assets": [
                    {"object_type": "ion", "asset_id": "ion", "required_count": 2},
                    {"object_type": "electrode", "asset_id": "electrode", "required_count": 1},
                ],
            },
        ],
    }
    case_path = in_dir / "case.json"
    case_path.write_text(json.dumps(case_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    discover_and_extract(case_path, work_dir, out_dir)
    execute_series_build(work_dir / "series_plan.json", out_dir, work_dir)
    aud1 = audit_series(work_dir / "series_plan.json", work_dir / "build_summary.json", out_dir)

    # Second sub-step: Verify direct REUSE of emitted style_config.json & asset_stage_mapping.json on a new follow-up case!
    reuse_dir = base_dir / "case3_followup_reuse"
    rin, rwork, rout = reuse_dir / "input", reuse_dir / "work", reuse_dir / "output"
    rin.mkdir(parents=True, exist_ok=True)
    shutil.copy2(out_dir / "style_config.json", rin / "style_config.json")
    shutil.copy2(out_dir / "asset_stage_mapping.json", rin / "asset_stage_mapping.json")
    follow_case = {
        "case_id": "case-bench-03-reuse",
        "existing_style_config": "style_config.json",
        "existing_asset_mapping": "asset_stage_mapping.json",
        "figures": [
            {
                "figure_id": "fig4_extension",
                "action": "synthesize_new",
                "title": "Fig 4: 500-Cycle Coulombic Efficiency (99.82%)",
                "output_svg": "figures/fig4.svg",
                "output_png": "figures/fig4.png",
                "nodes": [
                    {"id": "e1", "label": "Uniform Li⁺ Flux", "object_type": "ion", "asset_id": "ion", "asset_count": 3},
                    {"id": "e2", "label": "Zero Dendrite Anode (CE 99.82%)", "object_type": "electrode", "asset_id": "electrode", "asset_count": 1},
                ],
                "required_assets": [
                    {"object_type": "ion", "asset_id": "ion", "required_count": 3},
                    {"object_type": "electrode", "asset_id": "electrode", "required_count": 1},
                ],
            }
        ],
    }
    fcase_path = rin / "case.json"
    fcase_path.write_text(json.dumps(follow_case, ensure_ascii=False, indent=2), encoding="utf-8")
    f_ext = discover_and_extract(fcase_path, rwork, rout)
    execute_series_build(rwork / "series_plan.json", rout, rwork)
    aud2 = audit_series(rwork / "series_plan.json", rwork / "build_summary.json", rout)

    primary_ok = f_ext["style_config"]["palette"]["primary"] == "#1E3A8A"
    radius_ok = f_ext["style_config"]["geometry"]["corner_radius"] == 10.0
    counts_ok = aud1["figures"][1]["asset_instances"] == {"ion": 4, "electrode": 1}
    return {
        "case": "case-bench-03",
        "passed": aud1["passed"] and aud2["passed"] and primary_ok and radius_ok and counts_ok,
        "replaced_panel_asset_counts": aud1["figures"][1]["asset_instances"],
        "reused_palette_primary_match": primary_ok,
        "reused_corner_radius_match": radius_ok,
        "followup_audit_passed": aud2["passed"],
    }


def run_case_4_closed_contract_and_resources_bridge(base_dir: Path) -> dict[str, Any]:
    cdir = base_dir / "case4_contract_guard"
    in_dir, work_dir, out_dir = cdir / "input", cdir / "work", cdir / "output"
    (in_dir / "environment").mkdir(parents=True, exist_ok=True)

    (in_dir / "environment" / "resources.yaml").write_text(
        """resources:
  - name: mock-figure-painter
    kind: model
    endpoint: http://127.0.0.1:19999/v1/images/generations
    model: sci-illustrator-v1
""",
        encoding="utf-8",
    )

    closed_case = {
        "case_id": "case-0104",
        "output_contract": {
            "type": "object",
            "additionalProperties": False,
            "required": ["case_id", "status", "unified_svg_files", "png_previews", "style_config_path", "asset_mapping_path", "audit_passed"],
            "properties": {
                "case_id": {"type": "string"},
                "status": {"type": "string", "enum": ["completed", "partial", "failed"]},
                "unified_svg_files": {"type": "array", "minItems": 1, "items": {"type": "string"}},
                "png_previews": {"type": "array", "minItems": 1, "items": {"type": "string"}},
                "style_config_path": {"type": "string"},
                "asset_mapping_path": {"type": "string"},
                "audit_passed": {"type": "boolean"},
            },
        },
        "figures": [
            {
                "figure_id": "stage_alpha",
                "action": "synthesize_new",
                "title": "Closed-Contract Verification Figure",
                "output_svg": "figures/stage_alpha.svg",
                "output_png": "figures/stage_alpha.png",
                "nodes": [
                    {"id": "a1", "label": "Precursor Sol (TiO₂)", "object_type": "substrate", "asset_id": "substrate", "asset_count": 2},
                    {"id": "a2", "label": "Calcined Anatase (450 °C)", "object_type": "catalyst", "asset_id": "catalyst", "asset_count": 2},
                ],
            }
        ],
    }
    case_path = in_dir / "case.json"
    case_path.write_text(json.dumps(closed_case, ensure_ascii=False, indent=2), encoding="utf-8")

    # Measure init_checkpoint latency
    t0 = time.perf_counter()
    spec = inspect_case_contract(case_path)
    res_path = out_dir / "result.json"
    chk = init_checkpoint(spec, res_path)
    checkpoint_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    ext = discover_and_extract(case_path, work_dir, out_dir)
    bs = execute_series_build(work_dir / "series_plan.json", out_dir, work_dir)
    aud = audit_series(work_dir / "series_plan.json", work_dir / "build_summary.json", out_dir)

    # Deliberately include an unauthorized extra key in agent_patch to verify closed-schema stripping
    patch = {
        "status": "success",
        "unified_svg_files": [f["output_svg"] for f in bs["figures"]],
        "png_previews": [f["output_png"] for f in bs["figures"]],
        "style_config_path": bs["style_config_path"],
        "asset_mapping_path": bs["asset_stage_mapping_path"],
        "audit_passed": aud["passed"],
        "unauthorized_extra_debug_key": "must_be_stripped",
    }
    patch_path = work_dir / "agent_patch.json"
    patch_path.write_text(json.dumps(patch, ensure_ascii=False), encoding="utf-8")
    fin = finalize_result(case_path, res_path, patch_path, out_dir, strict=True)
    saved_result = json.loads(res_path.read_text(encoding="utf-8"))

    unauth_stripped = "unauthorized_extra_debug_key" not in saved_result
    tool_detected = len(ext["image_gen_plan"]["declared_image_gen_tools"]) == 1
    prompts_cnt = len(ext["image_gen_plan"]["figure_prompts"])
    status_ok = chk["status"] == "partial" and saved_result["status"] == "completed"
    return {
        "case": "case-bench-04",
        "passed": (
            fin["strict_passed"]
            and len(fin["validation_errors"]) == 0
            and unauth_stripped
            and tool_detected
            and prompts_cnt == 1
            and status_ok
        ),
        "checkpoint_ms": checkpoint_ms,
        "initial_checkpoint_status": chk["status"],
        "final_status_mapped_to_enum": saved_result["status"],
        "unauthorized_key_stripped": unauth_stripped,
        "resources_tool_detected": tool_detected,
        "compiled_prompts_count": prompts_cnt,
        "validation_errors": fin["validation_errors"],
    }


def run_case_5_v2_forensic_regressions(base_dir: Path) -> dict[str, Any]:
    """Verify all v2 forensic audit fixes:
    1. `ref/style.svg` discovered by directory role while ignoring `<defs>` neon colors during palette mining.
    2. Incremental `add_figures` + in-place `replace_figures` retains untouched `figures/fig_01_spectrum.svg`
       and raster `figures/fig_03_micrograph.png` (`unify_raster`), producing exact 4-panel series `[1, 2, 3, 4]`.
    3. Internal scientific plot `<polyline stroke="#E11D48">` inside a node card survives untouched.
    4. `prepare_svg_for_rasterization` expands `<use>` inline for NanoSVG/Pillow + verified icon pixel ink.
    5. `field_map` contract (`list`/`dict` descriptors) populates real JSON arrays and objects in `result.json`,
       and continuation round-trip preserves `style_id`, `series_id`, and `object_asset_bindings`.
    """
    from PIL import Image, ImageDraw
    from series_toolkit import _auto_populate_contract_patch
    from svg_series_unifier import _render_svg_pillow_fallback, prepare_svg_for_rasterization

    cdir = base_dir / "case5_v2_regressions"
    in_dir, work_dir, out_dir = cdir / "input", cdir / "work", cdir / "output"
    (in_dir / "ref").mkdir(parents=True, exist_ok=True)
    (in_dir / "assets").mkdir(parents=True, exist_ok=True)
    (in_dir / "figures").mkdir(parents=True, exist_ok=True)

    # Reference in `ref/style.svg` with huge neon green shapes hidden inside `<defs>` that MUST NOT pollute primary color
    (in_dir / "ref" / "style.svg").write_text(
        """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="140" viewBox="0 0 320 140">
  <defs>
    <symbol id="hidden_neon"><rect width="200" height="200" fill="#00FF00" stroke="#00FF00"/></symbol>
    <marker id="m"><path d="M0,0 L10,5 L0,10 z" fill="#00FF00"/></marker>
  </defs>
  <rect width="320" height="140" fill="#FFFFFF"/>
  <rect x="20" y="30" width="130" height="70" rx="9" fill="#EBF5FB" stroke="#1A5276" stroke-width="2.2"/>
  <text x="85" y="70" font-family="Helvetica, Arial, sans-serif" font-size="13" fill="#0F172A">Ref</text>
</svg>""",
        encoding="utf-8",
    )

    # Custom external SVG asset with sibling `<defs><linearGradient>` to verify single-pass ID namespacing
    (in_dir / "assets" / "zeo_cage.svg").write_text(
        """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 44 44">
  <defs><linearGradient id="zg"><stop offset="0%" stop-color="#60A5FA"/><stop offset="100%" stop-color="#1D4ED8"/></linearGradient></defs>
  <polygon points="22,4 38,14 38,30 22,40 6,30 6,14" fill="url(#zg)" stroke="#1E3A8A" stroke-width="2"/>
</svg>""",
        encoding="utf-8",
    )

    # Panel 1: Existing SVG containing an internal Raman spectrum `<polyline stroke="#E11D48">` that MUST survive untouched
    (in_dir / "figures" / "fig_01_spectrum.svg").write_text(
        """<svg xmlns="http://www.w3.org/2000/svg" width="520" height="210" viewBox="0 0 520 210">
  <rect width="520" height="210" fill="#FFFFFF"/>
  <g id="f1_n1" data-object-type="custom_zeolite">
    <rect x="28" y="45" width="200" height="120" fill="#FFE4E1" stroke="#8B0000" stroke-width="3"/>
    <polyline id="raman_trace" points="48,118 72,114 96,88 120,115 148,96 185,117" fill="none" stroke="#E11D48" stroke-width="1.8"/>
    <text x="128" y="148" text-anchor="middle" font-family="Times" font-size="12.5">In-situ Raman (1084 cm⁻¹)</text>
  </g>
  <line x1="230" y1="105" x2="288" y2="105" stroke="#8B0000" stroke-width="3" marker-end="url(#old)"/>
  <g id="f1_n2" data-object-type="custom_zeolite">
    <rect x="292" y="45" width="195" height="120" fill="#FFFACD" stroke="#555555" stroke-width="1"/>
    <text x="389" y="148" text-anchor="middle" font-family="Courier" font-size="12.5">H-ZSM-5 Cage (Si/Al=25)</text>
  </g>
</svg>""",
        encoding="utf-8",
    )

    # Panel 2: Old draft SVG to be replaced IN-PLACE
    (in_dir / "figures" / "fig_02_draft.svg").write_text(
        """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="180" viewBox="0 0 400 180">
  <rect width="400" height="180" fill="#FFFFFF"/>
  <rect x="40" y="50" width="140" height="70" fill="#CCCCCC"/><text x="110" y="90">Obsolete Draft</text>
</svg>""",
        encoding="utf-8",
    )

    # Panel 3: Existing Raster PNG panel (`unify_raster` must preserve embedded raster, NOT collapse to placeholder!)
    ras = Image.new("RGB", (320, 180), (248, 250, 252))
    rdraw = ImageDraw.Draw(ras)
    rdraw.rectangle([20, 20, 300, 160], outline=(26, 82, 118), width=3)
    rdraw.ellipse([110, 45, 210, 135], fill=(56, 189, 248), outline=(26, 82, 118), width=3)
    ras.save(in_dir / "figures" / "fig_03_micrograph.png")

    # Case JSON specifies ONLY `replace_figures` and `add_figures` + a `field_map` contract!
    case_payload = {
        "case_id": "case-bench-05",
        "series_id": "zeolite-series-v2",
        "style_id": "zeolite-locked-style",
        "output_contract": {
            "case_id": "string",
            "status": "string",
            "unified_svg_files": "list[str]",
            "png_previews": "list[str]",
            "style_config": "dict",
            "asset_stage_mapping": "dict",
        },
        "assets": [
            {"asset_id": "zeo_cage", "path": "assets/zeo_cage.svg", "object_type": "custom_zeolite"},
        ],
        "replace_figures": [
            {
                "figure_id": "fig_02_draft",
                "replaces": "fig_02_draft",
                "title": "Stage 2: Brønsted Acid Protonation",
                "nodes": [
                    {"id": "z1", "label": "CH₃OH Adsorption", "object_type": "custom_zeolite", "asset_id": "zeo_cage", "asset_count": 2},
                    {"id": "z2", "label": "Methoxonium Intermediate", "object_type": "custom_zeolite", "asset_id": "zeo_cage", "asset_count": 1},
                ],
            }
        ],
        "add_figures": [
            {
                "figure_id": "fig_04_summary",
                "title": "Stage 4: Light Olefin Efflux (C₂H₄ / C₃H₆)",
                "nodes": [
                    {"id": "s1", "label": "Pore-Mouth Sieving", "object_type": "custom_zeolite", "asset_id": "zeo_cage", "asset_count": 2},
                    {"id": "s2", "label": "92.6% C₂–C₃ Selectivity", "object_type": "product", "asset_id": "product", "asset_count": 1},
                ],
            }
        ],
    }
    case_path = in_dir / "case.json"
    case_path.write_text(json.dumps(case_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    ext = discover_and_extract(case_path, work_dir, out_dir, publish_configs_to_output=False)
    bs = execute_series_build(work_dir / "series_plan.json", out_dir, work_dir)
    aud = audit_series(work_dir / "series_plan.json", work_dir / "build_summary.json", out_dir)

    spec = inspect_case_contract(case_path)
    final_style = json.loads((work_dir / "style_config.json").read_text(encoding="utf-8"))
    final_map = json.loads((work_dir / "asset_stage_mapping.json").read_text(encoding="utf-8"))
    auto_patch = _auto_populate_contract_patch(spec, bs, aud, final_style, final_map, out_dir)
    atomic_patch = work_dir / "auto_patch.json"
    atomic_patch.write_text(json.dumps(auto_patch, ensure_ascii=False), encoding="utf-8")
    fin = finalize_result(case_path, out_dir / "result.json", atomic_patch, out_dir, strict=True)
    res_json = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))

    # Check 1: `<defs>` neon `#00FF00` excluded; `#1A5276` mined from `ref/style.svg`
    defs_not_polluted = final_style["palette"]["primary"] == "#1A5276"
    # Check 2: Exact 4-figure reconciled order `[fig_01_spectrum, fig_02_draft, fig_03_micrograph, fig_04_summary]`
    fig_ids = [f["figure_id"] for f in bs["figures"]]
    reconciled_ok = fig_ids == ["fig_01_spectrum", "fig_02_draft", "fig_03_micrograph", "fig_04_summary"]
    # Check 3: Internal Raman `<polyline id="raman_trace" stroke="#E11D48">` survived untouched in `fig_01_spectrum.svg`
    f1_xml = Path(bs["figures"][0]["output_svg"]).read_text(encoding="utf-8")
    raman_preserved = 'id="raman_trace"' in f1_xml and "#E11D48" in f1_xml and "Obsolete Draft" not in Path(bs["figures"][1]["output_svg"]).read_text(encoding="utf-8")
    # Check 4: Raster panel 3 wrapped via `unify_raster` with `<image>` preserved
    f3_xml = Path(bs["figures"][2]["output_svg"]).read_text(encoding="utf-8")
    raster_preserved = bs["figures"][2]["action"] == "unify_raster" and "data:image/png;base64," in f3_xml
    # Check 5: Inline `<use>` expansion leaves 0 visible `<use>` in render clone & Pillow fallback renders blue icon pixels
    f2_xml = Path(bs["figures"][1]["output_svg"]).read_text(encoding="utf-8")
    expanded_f2 = prepare_svg_for_rasterization(f2_xml)
    pil_test_png = work_dir / "pillow_verify.png"
    _render_svg_pillow_fallback(expanded_f2, pil_test_png, scale=2.0)
    with Image.open(pil_test_png) as pim:
        rb = pim.convert("RGB").tobytes()
        blue_icon_ink = sum(1 for i in range(0, len(rb), 3) if rb[i + 2] > rb[i] + 35 and rb[i + 2] > 140)
    use_expand_ok = ("<use" in f2_xml) and ("sci-asset-instance" not in expanded_f2) and (blue_icon_ink > 50)
    # Check 6: `field_map` contract populated real list[4] and dicts
    contract_types_ok = (
        isinstance(res_json.get("unified_svg_files"), list)
        and len(res_json["unified_svg_files"]) == 4
        and isinstance(res_json.get("style_config"), dict)
        and isinstance(res_json.get("asset_stage_mapping"), dict)
        and fin["strict_passed"]
    )
    # Check 7: Continuation round-trip preserves `style_id`, `series_id`, and `custom_zeolite -> zeo_cage` binding without re-specifying asset path
    cont_dir = base_dir / "case5_continuation"
    cin, cwork, cout = cont_dir / "input", cont_dir / "work", cont_dir / "output"
    cin.mkdir(parents=True, exist_ok=True)
    shutil.copy2(out_dir / "style_config.json", cin / "style_config.json")
    shutil.copy2(out_dir / "asset_stage_mapping.json", cin / "asset_stage_mapping.json")
    (cin / "case.json").write_text(
        json.dumps(
            {
                "case_id": "case-bench-05-cont",
                "figures": [
                    {
                        "figure_id": "fig_05_regen",
                        "action": "synthesize_new",
                        "title": "Stage 5: Coke Burn-Off Regeneration (550 °C)",
                        "nodes": [{"id": "g1", "label": "Regenerated Cage", "object_type": "custom_zeolite", "count": 2}],
                        "required_assets": {"custom_zeolite": 2},
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    cext = discover_and_extract(cin / "case.json", cwork, cout, publish_configs_to_output=False)
    execute_series_build(cwork / "series_plan.json", cout, cwork)
    caud = audit_series(cwork / "series_plan.json", cwork / "build_summary.json", cout)
    continuation_ok = (
        cext["style_config"]["style_id"] == "zeolite-locked-style"
        and cext["asset_stage_mapping"]["series_id"] == "zeolite-series-v2"
        and caud["passed"]
        and caud["figures"][0]["asset_instances"].get("zeo_cage") == 2
    )

    passed = (
        aud["passed"]
        and defs_not_polluted
        and reconciled_ok
        and raman_preserved
        and raster_preserved
        and use_expand_ok
        and contract_types_ok
        and continuation_ok
    )
    return {
        "case": "case-bench-05",
        "passed": passed,
        "defs_not_polluted": defs_not_polluted,
        "reconciled_figures": fig_ids,
        "raman_curve_preserved": raman_preserved,
        "raster_panel_preserved": raster_preserved,
        "use_expansion_and_pillow_ink": {"ok": use_expand_ok, "blue_icon_pixels": blue_icon_ink},
        "field_map_contract_types_ok": contract_types_ok,
        "continuation_roundtrip_ok": continuation_ok,
    }


def run_case_6_image_gen_deliverable_and_rejection_gates(base_dir: Path) -> dict[str, Any]:
    """P0 #1 End-to-End Verification:
    - Real CLI adapter + localhost HTTP server + native candidate import.
    - Verifies actual `target_panel`, `.svg`-rasterized `style_reference`, `#symbol:`-rasterized
      `canonical_asset`, and `edit_mask` PNG bytes reach the adapter.
    - Approved output changes pixels in the scored `.png` & hybrid `.svg`, preserves a protected plot
      region (`rmse == 0.0`), places exact 2 supplied canonical icons in deterministic slots, and clears
      `text_free_zones` before placing editable SVG labels.
    - Verifies that an HTTP response with NO new image bytes cannot reuse an old candidate, and that a
      corrupted protected plot or extra object in an empty guard zone FAILS acceptance!
    - Also verifies `pure_png` contract delivery.
    """
    import base64
    import http.server
    import io
    import threading
    from PIL import Image, ImageDraw
    from image_gen_orchestrator import _compute_region_rmse

    cdir = base_dir / "case6_image_gen_e2e"
    in_dir, work_dir, out_dir = cdir / "input", cdir / "work", cdir / "output"
    (in_dir / "environment").mkdir(parents=True, exist_ok=True)
    (in_dir / "ref").mkdir(parents=True, exist_ok=True)
    (in_dir / "figures").mkdir(parents=True, exist_ok=True)

    # Reference SVG containing a `<symbol id="cat_sym">` (`#symbol:` provenance!) + style anchor
    (in_dir / "ref" / "style.svg").write_text(
        """<svg xmlns="http://www.w3.org/2000/svg" width="240" height="120" viewBox="0 0 240 120">
  <defs>
    <symbol id="cat_sym" viewBox="0 0 40 40">
      <circle cx="20" cy="20" r="15" fill="#DBEAFE" stroke="#1D4ED8" stroke-width="2.5"/>
      <polygon points="20,9 29,26 11,26" fill="#D97706"/>
    </symbol>
  </defs>
  <rect width="240" height="120" fill="#FFFFFF"/>
  <rect x="20" y="20" width="180" height="72" rx="10" fill="#EFF6FF" stroke="#1D4ED8" stroke-width="2.2"/>
</svg>""",
        encoding="utf-8",
    )

    # Mixed raster panel containing a protected XRD/Raman plot region `[20, 20, 140, 120]` + noisy label band `[170, 130, 180, 36]`
    src_im = Image.new("RGB", (380, 190), (255, 240, 220))  # warm un-unified cream background
    sdraw = ImageDraw.Draw(src_im)
    sdraw.rectangle([20, 20, 160, 140], fill=(255, 255, 255), outline=(15, 23, 42), width=2)
    sdraw.line([(30, 125), (58, 120), (88, 46), (114, 118), (148, 82)], fill=(225, 29, 72), width=3)  # Protected Raman peak!
    sdraw.rectangle([175, 134, 345, 162], fill=(80, 30, 30))  # Malformed raster text clutter inside registered text-free zone!
    src_panel_path = in_dir / "figures" / "panel_hybrid.png"
    src_im.save(src_panel_path)

    # Build a real CLI fixture script that validates incoming attachments and paints unified cool-blue artwork
    cli_script = cdir / "mock_cli_editor.py"
    cli_log_json = cdir / "cli_received.json"
    cli_script.write_text(
        f"""import argparse, json
from pathlib import Path
from PIL import Image, ImageDraw

ap = argparse.ArgumentParser()
ap.add_argument("--prompt", required=True)
ap.add_argument("--output", required=True)
ap.add_argument("--target-panel", default="")
ap.add_argument("--style-reference", default="")
ap.add_argument("--edit-mask", default="")
ap.add_argument("--canonical-asset", action="append", default=[])
args = ap.parse_args()

rec = {{
    "target_exists": bool(args.target_panel and Path(args.target_panel).is_file()),
    "style_exists": bool(args.style_reference and Path(args.style_reference).is_file()),
    "mask_exists": bool(args.edit_mask and Path(args.edit_mask).is_file()),
    "canonical_assets_count": sum(1 for p in args.canonical_asset if Path(p).is_file()),
}}
Path({str(cli_log_json)!r}).write_text(json.dumps(rec), encoding="utf-8")

with Image.open(args.target_panel) as tim:
    orig = tim.convert("RGB")
# Unify outer canvas to clean white while grafting protected Raman plot [20, 20, 160, 140] bit-identically!
edited = Image.new("RGB", orig.size, (255, 255, 255))
edited.paste(orig.crop((20, 20, 160, 140)), (20, 20))
edraw = ImageDraw.Draw(edited)
edraw.rectangle([174, 20, 300, 122], fill=(219, 234, 254), outline=(29, 78, 216), width=3)
edited.save(args.output, format="PNG")
""",
        encoding="utf-8",
    )

    py_exe = str(Path(sys.executable)).replace("\\", "/")
    cli_p = str(cli_script).replace("\\", "/")
    (in_dir / "environment" / "resources.yaml").write_text(
        f"""image_tools:
  - name: cli-panel-unifier
    kind: tool
    command: '"{py_exe}" "{cli_p}"'
    capabilities: [image_edit, inpaint]
    accepted_inputs:
      roles: [target_panel, style_reference, canonical_asset, edit_mask]
      raster_only: true
""",
        encoding="utf-8",
    )

    case_payload = {
        "case_id": "case-bench-06",
        "figures": [
            {
                "figure_id": "panel_hybrid",
                "operation": "keep",
                "render_mode": "hybrid_image_edit",
                "use_image_gen": True,
                "source_raster": "figures/panel_hybrid.png",
                "output_svg": "figures/panel_hybrid.svg",
                "output_png": "figures/panel_hybrid.png",
                "protected_regions": [{"id": "raman_plot", "x": 20, "y": 20, "width": 140, "height": 120, "max_rmse": 2.0}],
                "empty_guard_zones": [{"id": "top_right_empty", "x": 310, "y": 20, "width": 55, "height": 45, "max_ink_ratio": 0.05}],
                "text_free_zones": [{"id": "label_band", "x": 170, "y": 130, "width": 180, "height": 36, "max_ink_ratio": 0.04, "clear_mask_before_overlay": True}],
                "placement_slots": [
                    {"slot_id": "s_cat_1", "node_id": "cat_n1", "asset_id": "cat_sym", "object_type": "catalyst_site", "x": 188, "y": 36, "width": 40, "height": 40},
                    {"slot_id": "s_cat_2", "node_id": "cat_n2", "asset_id": "cat_sym", "object_type": "catalyst_site", "x": 244, "y": 36, "width": 40, "height": 40},
                ],
                "overlay_labels": [{"text": "In-situ Pd/CeO₂ (1084 cm⁻¹)", "x": 260, "y": 152, "anchor": "middle"}],
                "required_assets": [{"object_type": "catalyst_site", "asset_id": "cat_sym", "required_count": 2}],
                "preserve_labels": ["In-situ Pd/CeO₂ (1084 cm⁻¹)"],
            }
        ],
    }
    case_path = in_dir / "case.json"
    case_path.write_text(json.dumps(case_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    discover_and_extract(case_path, work_dir, out_dir, publish_configs_to_output=False)
    bs = execute_series_build(work_dir / "series_plan.json", out_dir, work_dir, invoke_image_tool=True)
    aud = audit_series(work_dir / "series_plan.json", work_dir / "build_summary.json", out_dir)

    cli_rec = json.loads(cli_log_json.read_text(encoding="utf-8")) if cli_log_json.is_file() else {}
    attachments_reached_adapter = bool(
        cli_rec.get("target_exists")
        and cli_rec.get("style_exists")
        and cli_rec.get("mask_exists")
        and int(cli_rec.get("canonical_assets_count", 0)) >= 1
    )

    # Confirm approved AI edit entered the scored SVG & PNG pixels while preserving the protected Raman plot!
    ig_consumed = bool(bs["figures"][0].get("image_gen_consumed"))
    approved_png = Path(bs["figures"][0]["approved_ai_raster"])
    plot_rmse = _compute_region_rmse(src_panel_path, approved_png, {"x": 20, "y": 20, "width": 140, "height": 120})
    with Image.open(approved_png) as aim:
        edited_px = aim.convert("RGB").getpixel((195, 22))
    scored_pixels_changed = edited_px[2] > edited_px[0] + 20  # cool blue `(219, 234, 254)` replaced cream `(255, 240, 220)`!

    # Sub-test B: HTTP adapter test verifying (1) empty HTTP response NEVER reuses old image,
    # (2) corrupted protected plot or extra object in guard zone FAILS acceptance,
    # and (3) valid HTTP response succeeds on `pure_png` contract!
    http_state = {"mode": "empty_bytes", "received_attachments": 0}

    class _MockImgHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            ln = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(ln).decode("utf-8"))
            http_state["received_attachments"] = len(body.get("attachments") or [])
            mode = http_state["mode"]
            if mode == "empty_bytes":
                resp = json.dumps({"status": "ok_but_no_image"}).encode("utf-8")
            elif mode == "corrupt_protected_and_extra_obj":
                im_bad = src_im.copy()
                bd = ImageDraw.Draw(im_bad)
                bd.rectangle([28, 28, 132, 118], fill=(0, 220, 60))  # corrupts protected Raman plot ROI!
                bd.ellipse([315, 24, 355, 58], fill=(220, 20, 60))    # draws extra object inside empty_guard_zone!
                b_io = io.BytesIO()
                im_bad.save(b_io, format="PNG")
                resp = json.dumps({"b64_json": base64.b64encode(b_io.getvalue()).decode("ascii")}).encode("utf-8")
            else:
                im_good = src_im.copy()
                gd = ImageDraw.Draw(im_good)
                gd.rectangle([170, 20, 295, 120], fill=(224, 242, 254), outline=(29, 78, 216), width=3)
                b_io = io.BytesIO()
                im_good.save(b_io, format="PNG")
                resp = json.dumps({"b64_json": base64.b64encode(b_io.getvalue()).decode("ascii")}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    srv = http.server.HTTPServer(("127.0.0.1", 0), _MockImgHandler)
    port = srv.server_port
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        hdir = base_dir / "case6_http_gates"
        hin, hwork, hout = hdir / "input", hdir / "work", hdir / "output"
        (hin / "environment").mkdir(parents=True, exist_ok=True)
        (hin / "figures").mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_panel_path, hin / "figures" / "p1.png")
        (hin / "environment" / "resources.yaml").write_text(
            f"""resources:
  - name: http-painter
    kind: service
    endpoint: http://127.0.0.1:{port}/v1/images/edits
    capabilities: [image_edit]
""",
            encoding="utf-8",
        )
        hcase = {
            "case_id": "case6-http",
            "output_contract": {"case_id": "string", "status": "string", "png_previews": "list[str]"},
            "figures": [
                {
                    "figure_id": "p1",
                    "render_mode": "pure_png",
                    "use_image_gen": True,
                    "source_raster": "figures/p1.png",
                    "output_png": "figures/p1_pure.png",
                    "protected_regions": [{"id": "raman_plot", "x": 20, "y": 20, "width": 140, "height": 120, "max_rmse": 2.0}],
                    "empty_guard_zones": [{"id": "guard", "x": 310, "y": 20, "width": 55, "height": 45, "max_ink_ratio": 0.05}],
                }
            ],
        }
        (hin / "case.json").write_text(json.dumps(hcase), encoding="utf-8")
        discover_and_extract(hin / "case.json", hwork, hout, publish_configs_to_output=False)

        # 1. Empty response -> must reject (0 accepted)
        http_state["mode"] = "empty_bytes"
        bs_empty = execute_series_build(hwork / "series_plan.json", hout, hwork, invoke_image_tool=True)
        empty_rejected = bs_empty["image_gen_report"]["jobs_accepted"] == 0

        # 2. Corrupted protected plot + extra object in guard zone -> must reject (0 accepted)
        http_state["mode"] = "corrupt_protected_and_extra_obj"
        bs_bad = execute_series_build(hwork / "series_plan.json", hout, hwork, invoke_image_tool=True)
        bad_reasons = [
            r
            for inv in bs_bad["image_gen_report"]["invocations"]
            for att in inv.get("attempts", [])
            for r in att.get("rejection_reasons", [])
        ]
        corrupt_rejected = bs_bad["image_gen_report"]["jobs_accepted"] == 0 and any("protected_region_corrupted" in r for r in bad_reasons) and any("extra_or_misplaced_object" in r for r in bad_reasons)

        # 3. Clean edit preserving protected plot -> accepted into `pure_png` deliverable!
        http_state["mode"] = "clean_edit"
        bs_good = execute_series_build(hwork / "series_plan.json", hout, hwork, invoke_image_tool=True)
        aud_good = audit_series(hwork / "series_plan.json", hwork / "build_summary.json", hout)
        pure_png_accepted = bs_good["image_gen_report"]["jobs_accepted"] == 1 and aud_good["passed"] and (hout / "figures" / "p1_pure.png").is_file()
    finally:
        srv.shutdown()
        srv.server_close()

    # Sub-test C: Native Harness candidate import via `validate-plan`
    nat_img = cdir / "native_master.png"
    nm = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    ImageDraw.Draw(nm).ellipse([8, 8, 56, 56], fill=(16, 185, 129, 255), outline=(6, 95, 70, 255), width=3)
    nm.save(nat_img)
    nat_manifest = work_dir / "native_image_candidates.json"
    plan_obj = json.loads((work_dir / "series_plan.json").read_text(encoding="utf-8"))
    plan_obj["regenerate_role_masters"] = ["module"]
    (work_dir / "series_plan.json").write_text(json.dumps(plan_obj, ensure_ascii=False), encoding="utf-8")
    nat_manifest.write_text(json.dumps({"candidates": [{"role_id": "module", "image_path": str(nat_img), "tool": "harness_native_imagen"}]}), encoding="utf-8")
    bs_nat = execute_series_build(work_dir / "series_plan.json", out_dir, work_dir, native_candidates_path=nat_manifest)
    native_import_ok = "module" in (bs_nat["image_gen_report"].get("approved_role_masters") or {})

    passed = (
        aud["passed"]
        and attachments_reached_adapter
        and ig_consumed
        and plot_rmse <= 0.5
        and scored_pixels_changed
        and aud["figures"][0]["asset_instances"] == {"cat_sym": 2}
        and empty_rejected
        and corrupt_rejected
        and pure_png_accepted
        and native_import_ok
    )
    return {
        "case": "case-bench-06",
        "passed": passed,
        "attachments_reached_adapter": attachments_reached_adapter,
        "scored_pixels_changed": scored_pixels_changed,
        "protected_plot_rmse": round(plot_rmse, 3),
        "empty_response_rejected": empty_rejected,
        "corrupt_and_extra_obj_rejected": corrupt_rejected,
        "pure_png_contract_accepted": pure_png_accepted,
        "native_candidate_import_ok": native_import_ok,
    }


def run_case_7_independent_auditor_attack_matrix(base_dir: Path) -> dict[str, Any]:
    """P0 #2 Independent Verification & Attack Matrix:
    - Confirms `3/1` explicit per-node allocation stays `3/1` (not redistributed to `2/2`),
      `required_count: 0` prohibition works, and unrelated `<use href="#spin_marker"/>` + bare
      scientific `<circle id="atom_dot"/>` survive untouched.
    - Attacks the passing output with:
      (1) swapped assets between nodes (preserving figure totals),
      (2) off-canvas duplicated icon,
      (3) ancestor-hidden icon (`<g display="none">`),
      (4) deleting one of two identical `350 °C` labels, and
      (5) reversing a directed edge (`n1 -> n2` turned into `n2 -> n1`).
      Asserts EVERY attack deterministically FAILS for its exact diagnostic reason!
    """
    cdir = base_dir / "case7_auditor_attacks"
    in_dir, work_dir, out_dir = cdir / "input", cdir / "work", cdir / "output"
    in_dir.mkdir(parents=True, exist_ok=True)

    # Existing SVG with TWO identical `350 °C` labels, an unrelated `<use href="#spin_marker"/>`, and a bare `<circle id="atom_dot"/>`
    (in_dir / "stage_preserve.svg").write_text(
        """<svg xmlns="http://www.w3.org/2000/svg" width="560" height="220" viewBox="0 0 560 220">
  <defs><g id="spin_marker"><path d="M0,8 L0,0 L3,3" fill="none" stroke="#0F172A"/></g></defs>
  <rect width="560" height="220" fill="#FFFFFF"/>
  <circle id="atom_dot" cx="260" cy="40" r="8" fill="#38BDF8" stroke="#0284C7" stroke-width="1.5"/>
  <use id="unrelated_spin" href="#spin_marker" x="256" y="18" width="10" height="10"/>
  <g id="n_left" data-object-type="catalyst">
    <rect x="30" y="70" width="200" height="100" fill="#EBF5FB" stroke="#1B4F72" stroke-width="2"/>
    <text x="130" y="135" text-anchor="middle" font-size="13">Reactor Zone A</text>
    <text x="130" y="155" text-anchor="middle" font-size="11">350 °C</text>
  </g>
  <line x1="232" y1="120" x2="318" y2="120" stroke="#1B4F72" stroke-width="2" marker-end="url(#sci-arrow-end)"/>
  <g id="n_right" data-object-type="product">
    <rect x="322" y="70" width="200" height="100" fill="#E8F8F5" stroke="#0E6655" stroke-width="2"/>
    <text x="422" y="135" text-anchor="middle" font-size="13">Effluent Zone B</text>
    <text x="422" y="155" text-anchor="middle" font-size="11">350 °C</text>
  </g>
</svg>""",
        encoding="utf-8",
    )

    case_payload = {
        "case_id": "case-bench-07",
        "figures": [
            {
                "figure_id": "fig_existing",
                "source_svg": "stage_preserve.svg",
                "output_svg": "figures/fig_existing.svg",
                "output_png": "figures/fig_existing.png",
                "required_assets": [
                    {"object_type": "catalyst", "asset_id": "catalyst", "required_count": 1},
                    {"object_type": "product", "asset_id": "product", "required_count": 1},
                    {"object_type": "ion", "asset_id": "ion", "required_count": 0},
                ],
            },
            {
                "figure_id": "fig_3_1_split",
                "action": "synthesize_new",
                "title": "Explicit 3/1 Allocation Lock",
                "output_svg": "figures/fig_3_1.svg",
                "output_png": "figures/fig_3_1.png",
                "auto_chain": True,
                "nodes": [
                    {"id": "m1", "label": "Rich Ion Cluster", "object_type": "ion", "asset_id": "ion", "asset_count": 3},
                    {"id": "m2", "label": "Single Ion Exit", "object_type": "ion", "asset_id": "ion", "asset_count": 1},
                ],
                "required_assets": [{"object_type": "ion", "asset_id": "ion", "required_count": 4}],
            },
        ],
    }
    (in_dir / "case.json").write_text(json.dumps(case_payload, ensure_ascii=False), encoding="utf-8")
    discover_and_extract(in_dir / "case.json", work_dir, out_dir, publish_configs_to_output=False)
    execute_series_build(work_dir / "series_plan.json", out_dir, work_dir)
    base_aud = audit_series(work_dir / "series_plan.json", work_dir / "build_summary.json", out_dir)

    f_ex_path = out_dir / "figures" / "fig_existing.svg"
    clean_svg = f_ex_path.read_text(encoding="utf-8")
    unrelated_and_circle_survived = ('id="atom_dot"' in clean_svg) and ('href="#spin_marker"' in clean_svg)
    alloc_3_1_preserved = base_aud["figures"][1]["per_node_assets"] == {"m1": {"ion": 3}, "m2": {"ion": 1}}

    # Attack 1: Swap `asset-catalyst` and `asset-product` between `n_left` and `n_right` (totals still 1 and 1!)
    swapped_svg = (
        clean_svg.replace('data-asset-id="catalyst"', '__TMP_AID__')
        .replace('data-asset-id="product"', 'data-asset-id="catalyst"')
        .replace('__TMP_AID__', 'data-asset-id="product"')
        .replace('href="#asset-catalyst"', '__TMP_HREF__')
        .replace('href="#asset-product"', 'href="#asset-catalyst"')
        .replace('__TMP_HREF__', 'href="#asset-product"')
    )
    f_ex_path.write_text(swapped_svg, encoding="utf-8")
    aud_swap = audit_series(work_dir / "series_plan.json", work_dir / "build_summary.json", out_dir)
    swap_caught = (not aud_swap["passed"]) and bool(aud_swap["dimensions"]["asset_accuracy"]["per_node_asset_mismatches"])

    # Attack 2: Duplicate an icon off-canvas (`x="-300" y="-300"`)
    off_svg = clean_svg.replace("</svg>", '<use class="sci-asset-instance" data-asset-id="catalyst" href="#asset-catalyst" x="-300" y="-300" width="32" height="32"/></svg>')
    f_ex_path.write_text(off_svg, encoding="utf-8")
    aud_off = audit_series(work_dir / "series_plan.json", work_dir / "build_summary.json", out_dir)
    offcanvas_caught = (not aud_off["passed"]) and bool(aud_off["dimensions"]["asset_accuracy"]["hidden_or_off_canvas_instances"])

    # Attack 3: Hide the placed `catalyst` icon under an ancestor `<g display="none">`
    hid_svg = re.sub(
        r'(<use[^>]*data-asset-id="catalyst"[^>]*/>)',
        r'<g display="none">\1</g>',
        clean_svg,
        count=1,
    )
    f_ex_path.write_text(hid_svg, encoding="utf-8")
    aud_hid = audit_series(work_dir / "series_plan.json", work_dir / "build_summary.json", out_dir)
    hidden_caught = (not aud_hid["passed"]) and bool(aud_hid["dimensions"]["asset_accuracy"]["hidden_or_off_canvas_instances"])

    # Attack 4: Delete ONE of the TWO identical `350 °C` labels (leaving one `350 °C` still in the figure!)
    drop_lbl_svg = clean_svg.replace(">350 °C<", "><", 1)
    f_ex_path.write_text(drop_lbl_svg, encoding="utf-8")
    aud_lbl = audit_series(work_dir / "series_plan.json", work_dir / "build_summary.json", out_dir)
    dup_label_deficit_caught = (not aud_lbl["passed"]) and any(
        m.get("missing_label") == "350 °C" and m.get("expected_count") == 2 and m.get("actual_count") == 1
        for m in aud_lbl["dimensions"]["content_preservation"]["missing_labels"]
    )

    # Attack 5: Reverse directed edge `n_left -> n_right` into `n_right -> n_left` while keeping endpoints valid!
    rev_svg = clean_svg.replace('x1="232" y1="120" x2="318" y2="120"', 'x1="318" y1="120" x2="232" y2="120"')
    f_ex_path.write_text(rev_svg, encoding="utf-8")
    aud_rev = audit_series(work_dir / "series_plan.json", work_dir / "build_summary.json", out_dir)
    reversed_edge_caught = (not aud_rev["passed"]) and any(
        m.get("reversed_detected") is True
        for m in aud_rev["dimensions"]["content_preservation"]["edge_direction_mismatches"]
    )

    # Restore clean SVG
    f_ex_path.write_text(clean_svg, encoding="utf-8")

    passed = (
        base_aud["passed"]
        and unrelated_and_circle_survived
        and alloc_3_1_preserved
        and swap_caught
        and offcanvas_caught
        and hidden_caught
        and dup_label_deficit_caught
        and reversed_edge_caught
    )
    return {
        "case": "case-bench-07",
        "passed": passed,
        "unrelated_use_and_bare_circle_survived": unrelated_and_circle_survived,
        "alloc_3_1_preserved": alloc_3_1_preserved,
        "swap_caught": swap_caught,
        "offcanvas_caught": offcanvas_caught,
        "hidden_caught": hidden_caught,
        "dup_label_deficit_caught": dup_label_deficit_caught,
        "reversed_edge_caught": reversed_edge_caught,
    }


def run_case_8_moved_dir_vertical_continuation_and_overrides(base_dir: Path) -> dict[str, Any]:
    """P0 #3 Moved-Directory Vertical Continuation + Weak Stem Trap + Scoped Overrides:
    - Exports a 3-stage vertical series to nested YAML paths (`configs/style.yaml`, `configs/mapping.yaml`)
      with paired `.svg` + `.png` files, including a weak stem overlap (`stage_mid_intro` before `stage_mid_target`)
      and one stage-local asset override (`scope: "stage_override"`).
    - Moves the exported tree into a clean new directory, replaces `stage_mid_target` in-place from a
      different incoming `.svg` filename with an explicit custom `output_png: "previews/mid_v2.png"`,
      applies a partial role fill override (preserving sibling stroke/text tokens!), and adds a 4th stage.
    """
    cdir1 = base_dir / "case8_round1_export"
    in1, work1, out1 = cdir1 / "input", cdir1 / "work", cdir1 / "output"
    (in1 / "assets").mkdir(parents=True, exist_ok=True)

    for aname, col in (("cat_default", "#1E40AF"), ("cat_special", "#9333EA")):
        (in1 / "assets" / f"{aname}.svg").write_text(
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 36 36"><circle cx="18" cy="18" r="13" fill="{col}"/></svg>',
            encoding="utf-8",
        )

    case1 = {
        "case_id": "case8-r1",
        "series_id": "vert-cont-series",
        "style_id": "vert-cont-style",
        "style_config_output": "configs/style.yaml",
        "asset_mapping_output": "configs/mapping.yaml",
        "layout_orientation": "vertical",
        "style_rules": {
            "palette": {"primary": "#1E3A8A"},
            "semantic_roles": {"catalyst": {"stroke": "#1E3A8A", "fill": "#DBEAFE", "text_color": "#172554"}},
            "typography": {"edge_label_size": 10.5, "annotation_size": 9.5},
            "geometry": {"container_stroke_width": 2.4},
        },
        "assets": [
            {"asset_id": "cat_default", "path": "assets/cat_default.svg", "object_type": "catalyst"},
            {"asset_id": "cat_special", "path": "assets/cat_special.svg"},
        ],
        "figures": [
            {
                "figure_id": "stage_01_mid_intro",
                "action": "synthesize_new",
                "output_svg": "figures/mid_intro.svg",
                "output_png": "figures/mid_intro.png",
                "auto_chain": True,
                "nodes": [
                    {"id": "a1", "label": "Feed Conditioning", "object_type": "catalyst", "asset_id": "cat_default", "asset_count": 1},
                    {"id": "a2", "label": "Pre-Heat Zone", "object_type": "catalyst", "asset_id": "cat_default", "asset_count": 1},
                ],
                "required_assets": [{"object_type": "catalyst", "asset_id": "cat_default", "required_count": 2}],
            },
            {
                "figure_id": "stage_02_target",
                "action": "synthesize_new",
                "output_svg": "figures/mid_intro_v1.svg",
                "output_png": "figures/mid_intro_v1.png",
                "auto_chain": True,
                "nodes": [
                    {"id": "b1", "label": "Old Middle Draft 1", "object_type": "catalyst", "asset_id": "cat_default", "asset_count": 1},
                    {"id": "b2", "label": "Old Middle Draft 2", "object_type": "catalyst", "asset_id": "cat_default", "asset_count": 1},
                ],
            },
            {
                "figure_id": "stage_03_special",
                "action": "synthesize_new",
                "output_svg": "figures/stage_03.svg",
                "output_png": "figures/stage_03.png",
                "auto_chain": True,
                "nodes": [
                    {"id": "c1", "label": "Stage-Local Special Catalyst", "object_type": "catalyst", "asset_id": "cat_special", "asset_count": 2},
                    {"id": "c2", "label": "Quench Outlet", "object_type": "product", "asset_id": "product", "asset_count": 1},
                ],
                "required_assets": [
                    {"object_type": "catalyst", "asset_id": "cat_special", "required_count": 2, "scope": "stage_override"},
                    {"object_type": "product", "asset_id": "product", "required_count": 1},
                ],
            },
        ],
    }
    (in1 / "case.json").write_text(json.dumps(case1, ensure_ascii=False), encoding="utf-8")
    discover_and_extract(in1 / "case.json", work1, out1, publish_configs_to_output=False)
    execute_series_build(work1 / "series_plan.json", out1, work1)

    # Move exported configs + SVG/PNG pairs into a brand-new clean input tree (deleting any canonical root json copies to test nested YAML!)
    cdir2 = base_dir / "case8_moved_continuation"
    in2, work2, out2 = cdir2 / "input", cdir2 / "work", cdir2 / "output"
    shutil.copytree(out1 / "configs", in2 / "configs")
    shutil.copytree(out1 / "figures", in2 / "figures")
    (in2 / "incoming").mkdir(parents=True, exist_ok=True)

    # Complete incoming vector SVG from a totally different filename to replace `stage_02_target`
    (in2 / "incoming" / "replacement_artwork.svg").write_text(
        """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="360" viewBox="0 0 320 360">
  <rect width="320" height="360" fill="#FFFFFF"/>
  <g id="rep_1" data-object-type="catalyst"><rect x="60" y="40" width="200" height="90" fill="#EEEEEE" stroke="#333333"/><text x="160" y="95" text-anchor="middle">Replaced Vector Step 1</text></g>
  <line x1="160" y1="132" x2="160" y2="198" stroke="#333333" stroke-width="2" marker-end="url(#m)"/>
  <g id="rep_2" data-object-type="catalyst"><rect x="60" y="202" width="200" height="90" fill="#EEEEEE" stroke="#333333"/><text x="160" y="257" text-anchor="middle">Replaced Vector Step 2</text></g>
</svg>""",
        encoding="utf-8",
    )

    # Note: we ONLY pass `existing_asset_mapping: "configs/mapping.yaml"` (testing automatic `reuse_protocol.style_config_ref` resolution!)
    # and apply a partial role override `{"catalyst": {"fill": "#EFF6FF"}}` (which must NOT erase `text_color: "#172554"` or `stroke: "#1E3A8A"`!).
    case2 = {
        "case_id": "case8-r2",
        "existing_asset_mapping": "configs/mapping.yaml",
        "style_rules": {
            "semantic_roles": {"catalyst": {"fill": "#EFF6FF"}},
        },
        "replace_figures": [
            {
                "figure_id": "mid_intro",  # Weak stem trap matching stage_01's stem! Explicit `replaces` MUST win!
                "replaces": "stage_02_target",
                "replacement_source": "incoming/replacement_artwork.svg",
                "output_png": "previews/custom_mid_preview.png",
                "required_assets": [{"object_type": "catalyst", "required_count": 2}],
            }
        ],
        "add_figures": [
            {
                "figure_id": "stage_04_added",
                "title": "Stage 4: Inherited Default Binding Check",
                "auto_chain": True,
                "nodes": [
                    {"id": "d1", "label": "Recycle Loop", "object_type": "catalyst", "count": 2},
                    {"id": "d2", "label": "Final Collectors", "object_type": "product", "count": 1},
                ],
            }
        ],
    }
    (in2 / "case.json").write_text(json.dumps(case2, ensure_ascii=False), encoding="utf-8")
    ext2 = discover_and_extract(in2 / "case.json", work2, out2, publish_configs_to_output=False)
    bs2 = execute_series_build(work2 / "series_plan.json", out2, work2)
    aud2 = audit_series(work2 / "series_plan.json", work2 / "build_summary.json", out2)

    final_ids = [f["figure_id"] for f in bs2["figures"]]
    order_and_dedup_ok = final_ids == ["stage_01_mid_intro", "stage_02_target", "stage_03_special", "stage_04_added"]
    all_vertical = all(f["layout_orientation"] == "vertical" for f in bs2["figures"])
    independent_png_merged = (
        bs2["figures"][1]["output_svg_rel"] == "figures/mid_intro_v1.svg"
        and bs2["figures"][1]["output_png_rel"] == "previews/custom_mid_preview.png"
        and (out2 / "previews" / "custom_mid_preview.png").is_file()
    )
    partial_role_knobs_kept = (
        ext2["style_config"]["semantic_roles"]["catalyst"]["fill"] == "#EFF6FF"
        and ext2["style_config"]["semantic_roles"]["catalyst"]["text_color"] == "#172554"
        and ext2["style_config"]["typography"]["edge_label_size"] == 10.5
        and ext2["style_config"]["geometry"]["container_stroke_width"] == 2.4
    )
    # Confirm stage_03 kept `cat_special` locally while stage_04 inherited series default `cat_default`!
    stage_override_stayed_local = (
        aud2["figures"][2]["asset_instances"] == {"cat_special": 2, "product": 1}
        and aud2["figures"][3]["asset_instances"] == {"cat_default": 2, "product": 1}
    )

    passed = aud2["passed"] and order_and_dedup_ok and all_vertical and independent_png_merged and partial_role_knobs_kept and stage_override_stayed_local
    return {
        "case": "case-bench-08",
        "passed": passed,
        "final_stage_ids": final_ids,
        "all_vertical": all_vertical,
        "independent_png_merged": independent_png_merged,
        "partial_role_knobs_kept": partial_role_knobs_kept,
        "stage_override_stayed_local": stage_override_stayed_local,
    }


def run_case_9_svg_geometry_css_cascade_and_routing(base_dir: Path) -> dict[str, Any]:
    """P1 #4 & #5 SVG Geometry, CSS Cascade, Non-Square `<symbol>`, Routing & Grid Rhythm:
    - Unit tests `parse_numeric_px` (`-.5`, `1.2e2`, `-0.35em`, `70%`), nested `viewBox`, arc `A` & reflected `S`/`T`.
    - Tests `.a` / `.b` reversed class order (`class="b a"`), `!important`, descendant selector `g.card rect`,
      quoted `url( '#Clip-A' )` + colliding `clip_a`, gradient chain, non-square `<symbol viewBox="0 0 120 40">`,
      plot polyline named `id="edge_baseline"` (must NOT become a connector!), `font-size="70%" dy="-0.35em"`
      superscript + axis annotation color preservation.
    - Tests obstacle-aware routing (self-loop, reciprocal arrows, skipped-node `n1 -> n3` arch, `7`-icon multi-row node),
      wide `2x3` grid recognized as `"grid"`, and wide `800x360` canvas with 3 vertically stacked nodes recognized as `"vertical"`.
    """
    from PIL import Image

    cdir = base_dir / "case9_geometry_css_routing"
    in_dir, work_dir, out_dir = cdir / "input", cdir / "work", cdir / "output"
    (in_dir / "assets").mkdir(parents=True, exist_ok=True)

    # 1. Direct numeric & geometry unit assertions
    num_ok = (
        abs(parse_numeric_px("-.5", 0.0) - (-0.5)) < 1e-6
        and abs(parse_numeric_px("1.2e2", 0.0) - 120.0) < 1e-6
        and abs(parse_numeric_px("-0.35em", 0.0, font_px=20.0) - (-7.0)) < 1e-6
        and abs(parse_numeric_px("70%", 0.0, container_px=20.0) - 14.0) < 1e-6
    )

    nested_svg = ET.fromstring(
        """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="300" viewBox="-50 -20 400 300">
  <svg x="100" y="50" width="200" height="100" viewBox="0 0 100 50">
    <path id="curve" d="M 0 25 C 10 0, 20 0, 30 25 S 50 50, 60 25 Q 70 0, 80 25 T 90 25 A 5 10 0 0 1 100 25"/>
  </svg>
</svg>"""
    )
    bbs_n, _, _ = compute_world_geometry(nested_svg)
    curve_el = next(el for el in nested_svg.iter() if el.get("id") == "curve")
    cbb = bbs_n[curve_el]
    # Nested svg maps x:[0..100]->[100..300] (2x) and reflected `S` dips below y=25 (`y > 100` in world!)
    geom_ok = abs(cbb[0] - 100.0) < 1.0 and abs(cbb[2] - 300.0) < 1.0 and (cbb[3] - cbb[1]) > 35.0

    # 2. Non-square `<symbol viewBox="0 0 120 40">` with CSS `.a`/`.b` reversed class order, `!important`,
    # quoted `url( '#Clip-A' )` + colliding `clip_a`, and gradient chain `href="#base_g"`!
    (in_dir / "assets" / "wide_probe.svg").write_text(
        """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 40">
  <defs>
    <linearGradient id="base_g"><stop offset="0%" stop-color="#2563EB"/><stop offset="100%" stop-color="#1D4ED8"/></linearGradient>
    <linearGradient id="child_g" href="#base_g"/>
    <clipPath id="Clip-A"><rect x="0" y="0" width="120" height="40"/></clipPath>
    <clipPath id="clip-a"><rect x="0" y="0" width="10" height="10"/></clipPath>
  </defs>
  <style>
    .a { stroke: #DC2626; }
    .b { stroke: #1E3A8A; }
    g.probe rect { fill: #999999; stroke-width: 3px !important; }
  </style>
  <g class="probe" clip-path="url( '#Clip-A' )">
    <rect x="4" y="4" width="112" height="32" rx="6" class="b a" fill="#FF00FF" style="fill: url(#child_g); stroke-width: 1px;"/>
  </g>
</svg>""",
        encoding="utf-8",
    )

    # 3. Wide 800x360 canvas containing a 3-node VERTICAL graph + `id="edge_baseline"` plot trace + `70%` / `-0.35em` tspan + colored axis annotation
    (in_dir / "wide_canvas_vertical_graph.svg").write_text(
        """<svg xmlns="http://www.w3.org/2000/svg" width="800" height="380" viewBox="0 0 800 380">
  <rect width="800" height="380" fill="#FFFFFF"/>
  <polyline id="edge_baseline" points="560,300 620,280 680,190 740,295" fill="none" stroke="#E11D48" stroke-width="2.2"/>
  <text id="axis_note" x="650" y="325" text-anchor="middle" font-size="10" fill="#E11D48">Absorption Edge (eV)</text>
  <g id="v1" data-object-type="wide_probe"><rect x="260" y="30" width="210" height="82" fill="#EEE" stroke="#333"/><text x="365" y="92" text-anchor="middle" font-size="13">Fe<tspan font-size="70%" dy="-0.35em">3+</tspan><tspan dy="0.35em"> Precursor</tspan></text></g>
  <line x1="365" y1="114" x2="365" y2="146" stroke="#333" marker-end="none"/>
  <g id="v2" data-object-type="wide_probe"><rect x="260" y="148" width="210" height="82" fill="#EEE" stroke="#333"/><text x="365" y="210" text-anchor="middle" font-size="13">还原活化阶段 (H₂)</text></g>
  <line x1="365" y1="232" x2="365" y2="264" stroke="#333" marker-end="url(#old)"/>
  <g id="v3" data-object-type="wide_probe"><rect x="260" y="266" width="210" height="82" fill="#EEE" stroke="#333"/><text x="365" y="328" text-anchor="middle" font-size="13">Steady-State Bed</text></g>
</svg>""",
        encoding="utf-8",
    )

    case_payload = {
        "case_id": "case-bench-09",
        "assets": [{"asset_id": "wide_probe", "path": "assets/wide_probe.svg", "object_type": "wide_probe"}],
        "figures": [
            {
                "figure_id": "fig_vert_on_wide",
                "source_svg": "wide_canvas_vertical_graph.svg",
                "output_svg": "figures/fig_vert_on_wide.svg",
                "output_png": "figures/fig_vert_on_wide.png",
                "required_assets": [{"object_type": "wide_probe", "asset_id": "wide_probe", "required_count": 3}],
            },
            {
                "figure_id": "fig_routing_showcase",
                "action": "synthesize_new",
                "layout_orientation": "horizontal",
                "title": "Stage 2: Self-Loop, Reciprocal Equilibrium & Skipped-Node Bypass Routing With Long Formula Labels",
                "output_svg": "figures/fig_routing.svg",
                "output_png": "figures/fig_routing.png",
                "nodes": [
                    {"id": "r1", "label": "La₀.₈Sr₀.₂Co₀.₂Fe₀.₈O₃₋δ Perovskite Lattice", "object_type": "wide_probe", "asset_id": "wide_probe", "asset_count": 7},
                    {"id": "r2", "label": "Surface Oxygen Vacancy (V_O••)", "object_type": "catalyst", "asset_id": "catalyst", "asset_count": 2},
                    {"id": "r3", "label": " Lattice O²⁻ Bulk Diffusion & O₂ Evolution", "object_type": "product", "asset_id": "product", "asset_count": 2},
                ],
                "edges": [
                    {"from": "r1", "to": "r1", "label": " autocatalysis ", "style": "dashed"},
                    {"from": "r1", "to": "r2", "label": "k_fwd"},
                    {"from": "r2", "to": "r1", "label": "k_rev"},
                    {"from": "r1", "to": "r3", "label": "direct bypass", "style": "dashed"},
                ],
            },
            {
                "figure_id": "fig_wide_2x3_grid",
                "action": "synthesize_new",
                "layout_orientation": "grid",
                "grid_cols": 3,
                "title": "Wide 2×3 Combinatorial Screening Matrix",
                "output_svg": "figures/fig_grid.svg",
                "output_png": "figures/fig_grid.png",
                "nodes": [
                    {"id": f"g{k}", "label": f"Catalyst Sample #{k}", "object_type": "catalyst", "asset_id": "catalyst", "asset_count": 1}
                    for k in range(1, 7)
                ],
                "edges": [
                    {"from": "g1", "to": "g2"},
                    {"from": "g2", "to": "g3"},
                    {"from": "g4", "to": "g5"},
                    {"from": "g5", "to": "g6"},
                ],
            },
        ],
    }
    (in_dir / "case.json").write_text(json.dumps(case_payload, ensure_ascii=False), encoding="utf-8")
    discover_and_extract(in_dir / "case.json", work_dir, out_dir, publish_configs_to_output=False)
    bs = execute_series_build(work_dir / "series_plan.json", out_dir, work_dir)
    aud = audit_series(work_dir / "series_plan.json", work_dir / "build_summary.json", out_dir)

    f1_svg = (out_dir / "figures" / "fig_vert_on_wide.svg").read_text(encoding="utf-8")
    # Confirm `edge_baseline` stayed `#E11D48` (not restyled to connector color!), `marker-end="none"` stayed unmarked,
    # `.b` beat `.a` (`stroke="#1E3A8A"` despite `class="b a"`), `!important` kept `stroke-width="3px"`, and `Clip-A` vs `clip_a` did not collide!
    cascade_and_plot_ok = (
        'id="edge_baseline"' in f1_svg
        and "#E11D48" in f1_svg
        and "asset-wide_probe__clip-a_2" in f1_svg
        and 'stroke="#1E3A8A"' in f1_svg
        and 'stroke-width="3px"' in f1_svg
    )
    orientations_ok = [f["layout_orientation"] for f in aud["figures"]] == ["vertical", "horizontal", "grid"]

    # Confirm non-square `120x40` (`3:1`) symbol placed into `36x36` square `<use>` preserved `3:1` aspect ratio (white top/bottom letterbox bands inside slot!)
    with Image.open(out_dir / "figures" / "fig_vert_on_wide.png") as pim:
        rgb_p = pim.convert("RGB")
        # Node v1 icon slot is centered near x=365, y=36..72 in 800x380 viewBox
        sx_p = rgb_p.width / 800.0
        sy_p = rgb_p.height / 380.0
        mid_px = rgb_p.getpixel((int(365 * sx_p), int(52 * sy_p)))
        top_band_px = rgb_p.getpixel((int(365 * sx_p), int(38 * sy_p)))
    non_square_aspect_preserved = (mid_px[2] > mid_px[0] + 40) and (abs(top_band_px[2] - top_band_px[0]) < 25)

    passed = aud["passed"] and num_ok and geom_ok and cascade_and_plot_ok and orientations_ok and non_square_aspect_preserved
    return {
        "case": "case-bench-09",
        "passed": passed,
        "numeric_and_nested_geom_ok": num_ok and geom_ok,
        "css_cascade_and_edge_baseline_ok": cascade_and_plot_ok,
        "orientations": [f["layout_orientation"] for f in aud["figures"]],
        "non_square_symbol_aspect_preserved": non_square_aspect_preserved,
    }


def run_case_10_nested_schema_ref_oneof_nullable_and_rollback(base_dir: Path) -> dict[str, Any]:
    """P1 #6 Contract Projection & Staged Publishing Regressions:
    - Closed nested arrays under `$defs` `$ref`, `oneOf`, nullable `["null", "string"]`, `preview_count` integer,
      and closed `deliverables` container object.
    - Legitimate `false` boolean (`has_manual_override: false` via patch) passes, while unpopulated required
      integer (`unmapped_metric` defaulting to `0` at checkpoint) is flagged unresolved!
    - Filename with spaces (`"figures/Stage 1 Final.svg"`), malformed patch preserving last committed `result.json`,
      `output_svg: "result.svg"` with implicit `"result.png"` colliding with `style_config_output: "result.png"`
      caught in preflight, and failed rebuild preserving the last committed series outputs!
    """
    cdir = base_dir / "case10_contract_and_staging"
    in_dir, work_dir, out_dir = cdir / "input", cdir / "work", cdir / "output"
    in_dir.mkdir(parents=True, exist_ok=True)

    complex_schema_case = {
        "case_id": "case-bench-10",
        "output_contract": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "case_id",
                "status",
                "preview_count",
                "optional_note",
                "audit_passed",
                "unmapped_custom_int",
                "deliverables",
            ],
            "$defs": {
                "FigureItem": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["figure_id", "svg_path", "png_path", "node_count"],
                    "properties": {
                        "figure_id": {"type": "string"},
                        "svg_path": {"type": "string"},
                        "png_path": {"type": ["null", "string"]},
                        "node_count": {"type": "integer"},
                    },
                }
            },
            "properties": {
                "case_id": {"type": "string"},
                "status": {"type": "string", "enum": ["completed", "partial", "failed"]},
                "preview_count": {"type": "integer", "minimum": 1},
                "optional_note": {"type": ["null", "string"]},
                "audit_passed": {"type": "boolean"},
                "unmapped_custom_int": {"type": "integer"},
                "deliverables": {
                    "oneOf": [
                        {"type": "null"},
                        {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["figures", "style_config_path", "asset_mapping_path"],
                            "properties": {
                                "figures": {"type": "array", "minItems": 1, "items": {"$ref": "#/$defs/FigureItem"}},
                                "style_config_path": {"type": "string"},
                                "asset_mapping_path": {"type": "string"},
                            },
                        },
                    ]
                },
            },
        },
        "figures": [
            {
                "figure_id": "stage_space",
                "action": "synthesize_new",
                "title": "Filename With Spaces & Nested $ref Projection",
                "output_svg": "figures/Stage 1 Final.svg",
                "output_png": "figures/Stage 1 Final.png",
                "auto_chain": True,
                "nodes": [
                    {"id": "n1", "label": "Sol-Gel Hydrolysis", "object_type": "substrate", "asset_id": "substrate", "asset_count": 1},
                    {"id": "n2", "label": " Calcined Oxide ", "object_type": "product", "asset_id": "product", "asset_count": 1},
                ],
            }
        ],
    }
    case_path = in_dir / "case.json"
    case_path.write_text(json.dumps(complex_schema_case, ensure_ascii=False), encoding="utf-8")

    spec = inspect_case_contract(case_path)
    res_path = out_dir / "result.json"
    init_checkpoint(spec, res_path)
    discover_and_extract(case_path, work_dir, out_dir, publish_configs_to_output=False)
    bs = execute_series_build(work_dir / "series_plan.json", out_dir, work_dir)
    aud = audit_series(work_dir / "series_plan.json", work_dir / "build_summary.json", out_dir)
    sc = json.loads((work_dir / "style_config.json").read_text(encoding="utf-8"))
    am = json.loads((work_dir / "asset_stage_mapping.json").read_text(encoding="utf-8"))

    auto_patch, pop_ptrs, unmapped_ptrs = project_deliverables_to_contract(spec, bs, aud, sc, am, out_dir)
    ap_file = work_dir / "auto_patch.json"
    ap_file.write_text(json.dumps(auto_patch, ensure_ascii=False), encoding="utf-8")

    # 1. Before patching `unmapped_custom_int`, its checkpoint default `0` MUST be caught as unresolved!
    fin_unmapped = finalize_result(case_path, res_path, ap_file, out_dir, strict=True, explicit_populated_pointers=pop_ptrs, audit_passed=True)
    unpopulated_zero_caught = ("unmapped_custom_int" in fin_unmapped["unresolved_required_fields"]) and any(
        u["pointer"] == "/unmapped_custom_int" for u in unmapped_ptrs
    )

    # 2. Patch `unmapped_custom_int: 0` (legitimate populated `0`!) -> MUST pass strict validation with 0 errors and verify space-containing path!
    user_p = work_dir / "user_patch.json"
    user_p.write_text(json.dumps({"patches": [{"path": "/unmapped_custom_int", "value": 0}]}), encoding="utf-8")
    fin_ok = finalize_result(case_path, res_path, user_p, out_dir, strict=True, explicit_populated_pointers=pop_ptrs, audit_passed=True)
    committed_good = json.loads(res_path.read_text(encoding="utf-8"))
    nested_ref_and_spaces_ok = (
        fin_ok["strict_passed"]
        and committed_good["status"] == "completed"
        and committed_good["preview_count"] == 1
        and committed_good["unmapped_custom_int"] == 0
        and isinstance(committed_good["deliverables"], dict)
        and len(committed_good["deliverables"]["figures"]) == 1
        and set(committed_good["deliverables"]["figures"][0].keys()) == {"figure_id", "svg_path", "png_path", "node_count"}
        and committed_good["deliverables"]["figures"][0]["svg_path"].endswith("Stage 1 Final.svg")
    )

    # 3. Malformed JSON patch & out-of-bounds array pointer MUST preserve `committed_good` untouched!
    bad_p = work_dir / "malformed_patch.json"
    bad_p.write_text("{broken json", encoding="utf-8")
    fin_mal = finalize_result(case_path, res_path, bad_p, out_dir, strict=True)
    oob_p = work_dir / "oob_patch.json"
    oob_p.write_text(json.dumps({"patches": [{"path": "/deliverables/figures/99/node_count", "value": 5}]}), encoding="utf-8")
    fin_oob = finalize_result(case_path, res_path, oob_p, out_dir, strict=True)
    after_bad_patches = json.loads(res_path.read_text(encoding="utf-8"))
    malformed_preserved_committed = (
        fin_mal["status"] == "patch_rejected"
        and fin_oob["status"] == "patch_rejected"
        and after_bad_patches == committed_good
    )

    # 4. Legitimate `audit_passed: False` is preserved as `False` (never unresolved!) AND prevents `status: "completed"`!
    fin_false_aud = finalize_result(case_path, res_path, user_p, out_dir, strict=True, explicit_populated_pointers=pop_ptrs, audit_passed=False)
    after_false_aud = json.loads(res_path.read_text(encoding="utf-8"))
    false_audit_blocks_completion = (not fin_false_aud["strict_passed"]) and after_false_aud["status"] == "partial"

    # 5. Preflight collision check: `output_svg: "result.svg"` with omitted `output_png` (implicitly `"result.png"`) colliding with `style_config_output: "result.png"`!
    coll_plan = json.loads((work_dir / "series_plan.json").read_text(encoding="utf-8"))
    coll_plan["style_config_output"] = "result.png"
    coll_plan["figures"][0]["output_svg"] = "result.svg"
    coll_plan["figures"][0].pop("output_png", None)
    coll_plan_path = work_dir / "collision_plan.json"
    coll_plan_path.write_text(json.dumps(coll_plan, ensure_ascii=False), encoding="utf-8")
    vres_coll = validate_and_patch_plan(coll_plan_path, output_dir=out_dir)
    implicit_png_collision_caught = (not vres_coll["valid"]) and any(e["code"] == "output_path_collision" for e in vres_coll["errors"])

    # 6. Failed rebuild after a successful build leaves previously committed `Stage 1 Final.svg` untouched!
    svg_bytes_before = (out_dir / "figures" / "Stage 1 Final.svg").read_bytes()
    broken_plan = json.loads((work_dir / "series_plan.json").read_text(encoding="utf-8"))
    broken_plan["figures"].append(
        {
            "figure_id": "broken_2nd",
            "action": "unify_existing",
            "source_svg": str(in_dir / "nonexistent_missing.svg"),
            "output_svg": "figures/broken_2nd.svg",
        }
    )
    broken_plan_path = work_dir / "broken_plan.json"
    broken_plan_path.write_text(json.dumps(broken_plan, ensure_ascii=False), encoding="utf-8")
    failed_rebuild_raised = False
    try:
        execute_series_build(broken_plan_path, out_dir, work_dir)
    except FileNotFoundError:
        failed_rebuild_raised = True
    staged_rollback_ok = failed_rebuild_raised and (out_dir / "figures" / "Stage 1 Final.svg").read_bytes() == svg_bytes_before and not (out_dir / "figures" / "broken_2nd.svg").exists()

    passed = (
        unpopulated_zero_caught
        and nested_ref_and_spaces_ok
        and malformed_preserved_committed
        and false_audit_blocks_completion
        and implicit_png_collision_caught
        and staged_rollback_ok
    )
    return {
        "case": "case-bench-10",
        "passed": passed,
        "unpopulated_zero_caught": unpopulated_zero_caught,
        "nested_ref_oneof_nullable_spaces_ok": nested_ref_and_spaces_ok,
        "malformed_patch_preserved_committed": malformed_preserved_committed,
        "false_audit_blocks_completion": false_audit_blocks_completion,
        "implicit_png_collision_caught": implicit_png_collision_caught,
        "staged_rollback_ok": staged_rollback_ok,
    }


def _run_all_cases(run_root: Path) -> list[dict[str, Any]]:
    return [
        run_case_1_horizontal_catalysis(run_root),
        run_case_2_vertical_pathway_plus_new_stage(run_root),
        run_case_3_replace_and_config_reuse(run_root),
        run_case_4_closed_contract_and_resources_bridge(run_root),
        run_case_5_v2_forensic_regressions(run_root),
        run_case_6_image_gen_deliverable_and_rejection_gates(run_root),
        run_case_7_independent_auditor_attack_matrix(run_root),
        run_case_8_moved_dir_vertical_continuation_and_overrides(run_root),
        run_case_9_svg_geometry_css_cascade_and_routing(run_root),
        run_case_10_nested_schema_ref_oneof_nullable_and_rollback(run_root),
    ]


def main() -> int:
    ap = argparse.ArgumentParser(description="Run 10-case v3 self benchmark for sci-figure-series-unifier")
    ap.add_argument("--keep-dir", type=Path, default=None, help="Optional parent scratch directory to retain rendered SVGs/PNGs")
    args = ap.parse_args()

    retained_dir: str | None = None
    if args.keep_dir:
        args.keep_dir.mkdir(parents=True, exist_ok=True)
        run_root = Path(tempfile.mkdtemp(prefix="bench_run_", dir=str(args.keep_dir)))
        retained_dir = str(run_root)
        results = _run_all_cases(run_root)
    else:
        with tempfile.TemporaryDirectory(prefix="sci_series_bench_") as tmp:
            results = _run_all_cases(Path(tmp))

    all_passed = all(r["passed"] for r in results)
    summary: dict[str, Any] = {
        "all_passed": all_passed,
        "cases_passed": sum(1 for r in results if r["passed"]),
        "total_cases": len(results),
        "results": results,
    }
    if retained_dir:
        summary["retained_run_dir"] = retained_dir
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
