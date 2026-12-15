#!/usr/bin/env python3
"""Reproducible 4-Case Synthetic Benchmark & Regression Suite for `sci-figure-bilingual-typesetter`.

Runs with `python -B scripts/self_benchmark.py` (uses temporary workspace by default so zero binary
artifacts are ever written inside the submission package; pass `--keep-dir <dir>` to save visual samples).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from font_engine import FontStack  # noqa: E402
from text_rules import has_cjk  # noqa: E402


def _make_case1_svg(svg_path: Path) -> None:
    """Create a synthetic scientific catalysis SVG with <defs> trap, inline <tspan> formula, <g transform>, boxes, and curve."""
    svg_xml = """<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="900" height="520" viewBox="0 0 900 520">
  <defs>
    <text id="hidden_defs_trap">Catlyst: Fe2O3</text>
  </defs>
  <rect x="0" y="0" width="900" height="520" fill="#FFFFFF"/>
  <g transform="translate(20, 15)">
    <text id="panel_a" x="10" y="22" font-size="18" font-weight="bold" fill="#111827">(a)</text>
    <!-- Flowchart boxes (with inline formula tspans inside lbl_cat) -->
    <rect x="30" y="45" width="230" height="74" rx="8" fill="#EBF4FF" stroke="#2563EB" stroke-width="2"/>
    <text id="lbl_cat" x="145" y="87" font-size="16" text-anchor="middle" fill="#1E3A8A">Catlyst: Fe<tspan font-size="12">2</tspan>O<tspan font-size="12">3</tspan></text>

    <line x1="260" y1="82" x2="315" y2="82" stroke="#2563EB" stroke-width="2.5"/>
    <polygon points="315,76 328,82 315,88" fill="#2563EB"/>

    <rect x="330" y="45" width="245" height="74" rx="8" fill="#ECFDF5" stroke="#059669" stroke-width="2"/>
    <text id="lbl_size" x="452" y="87" font-size="16" text-anchor="middle" fill="#065F46">Partical Size: 50 um</text>

    <line x1="575" y1="82" x2="625" y2="82" stroke="#059669" stroke-width="2.5"/>
    <polygon points="625,76 638,82 625,88" fill="#059669"/>

    <rect x="640" y="45" width="210" height="74" rx="8" fill="#FEF3C7" stroke="#D97706" stroke-width="2"/>
    <text id="lbl_rate" x="745" y="87" font-size="15" text-anchor="middle" fill="#92400E">Rate: 3.2 x 10-6 mol/L</text>

    <!-- Reaction coordinate energy curve -->
    <line x1="60" y1="440" x2="820" y2="440" stroke="#374151" stroke-width="2"/>
    <line x1="60" y1="440" x2="60" y2="175" stroke="#374151" stroke-width="2"/>
    <path d="M 85 370 C 210 370, 270 210, 390 210 C 510 210, 580 405, 780 405" fill="none" stroke="#DC2626" stroke-width="3"/>
    <circle cx="390" cy="210" r="5" fill="#DC2626"/>
    <circle cx="780" cy="405" r="5" fill="#2563EB"/>

    <text id="lbl_dg" x="405" y="185" font-size="15" text-anchor="middle" fill="#991B1B">Gibbs Energy dg = -24.5 +- 0.8 kJ/mol</text>
    <text id="lbl_sig" x="655" y="372" font-size="15" text-anchor="middle" fill="#1F2937">Signifcant (p&lt;0.01) at 80oC</text>
  </g>
</svg>
"""
    svg_path.write_text(svg_xml, encoding="utf-8", newline="\n")


def _make_case2_raster_png(png_path: Path, font_stack: FontStack) -> list[dict[str, Any]]:
    """Create a 920x540 scientific process & kinetic curve PNG with shaded boxes and crowded callouts."""
    w, h = 920, 540
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    # Top 3 shaded process boxes + connecting arrows
    boxes = [
        (35, 36, 285, 132, (232, 243, 252), (37, 99, 235)),
        (335, 36, 585, 132, (236, 253, 245), (5, 150, 105)),
        (635, 36, 885, 132, (255, 244, 230), (217, 119, 6)),
    ]
    for x0, y0, x1, y1, fill_c, stroke_c in boxes:
        draw.rectangle([x0, y0, x1, y1], fill=fill_c, outline=stroke_c, width=2)

    # Arrows between boxes
    for ax0, ax1 in ((286, 333), (586, 633)):
        draw.line([(ax0, 84), (ax1 - 8, 84)], fill=(71, 85, 105), width=3)
        draw.polygon([(ax1 - 8, 78), (ax1, 84), (ax1 - 8, 90)], fill=(71, 85, 105))

    # Bottom plot frame + kinetic curve
    draw.line([(80, 470), (860, 470)], fill=(31, 41, 55), width=2)
    draw.line([(80, 470), (80, 195)], fill=(31, 41, 55), width=2)
    pts = []
    for px in range(95, 840, 6):
        t = (px - 95) / 745.0
        py = 445 - int(225 * np.exp(-((t - 0.42) ** 2) / 0.032))
        pts.append((px, py))
    draw.line(pts, fill=(220, 38, 38), width=3)

    # Control dashed curve
    ctrl_pts = []
    for px in range(95, 840, 6):
        t = (px - 95) / 745.0
        py = 452 - int(85 * np.exp(-((t - 0.45) ** 2) / 0.05))
        ctrl_pts.append((px, py))
    draw.line(ctrl_pts, fill=(37, 99, 235), width=2)

    img_rgba = img.convert("RGBA")
    # Render 5 short typo labels (including 2 crowded peak labels near x=410..470!)
    seed_specs = [
        ("B01", "Step 1: Activtion", (110, 74), 16, (30, 58, 138, 255), "box_group"),
        ("B02", "Step 2: Synthsis", (412, 74), 16, (6, 95, 70, 255), "box_group"),
        ("B03", "Step 3: Annealng", (712, 74), 16, (146, 64, 14, 255), "box_group"),
        ("C01", "Peak 25mg/L", (385, 188), 15, (153, 27, 27, 255), "callout_group"),
        ("C02", "Ctrl 8.4mg/L", (475, 192), 15, (30, 64, 175, 255), "callout_group"),
    ]
    recorded_labels: list[dict[str, Any]] = []
    for lid, txt, xy, fs, col, grp in seed_specs:
        res = font_stack.render_block_to_canvas(
            img_rgba, xy, [{"text": txt, "role": "primary"}], primary_px=fs, fill_rgba=col, align="left"
        )
        bb = res["bbox"]
        # Intentionally loosen B01 bbox leftward to touch box border at x=35 (tests border-crossing stroke protection!)
        if lid == "B01":
            bb = [35.0, bb[1] - 2.0, bb[2] + 3.0, bb[3] + 2.0]
        recorded_labels.append({"id": lid, "original_text": txt, "bbox": bb, "group": grp})

    img_rgba.convert("RGB").save(str(png_path), format="PNG")
    return recorded_labels


def _make_case3_raster_png(png_path: Path, font_stack: FontStack) -> list[dict[str, Any]]:
    """Create a 780x420 photocatalytic CO2 reduction schematic PNG with English typo labels."""
    w, h = 780, 420
    img = Image.new("RGB", (w, h), (252, 253, 255))
    draw = ImageDraw.Draw(img)
    draw.ellipse([270, 120, 510, 340], fill=(238, 246, 255), outline=(37, 99, 235), width=3)
    draw.line([(120, 180), (268, 205)], fill=(217, 119, 6), width=3)
    draw.line([(512, 205), (650, 180)], fill=(5, 150, 105), width=3)

    img_rgba = img.convert("RGBA")
    seeds = [
        ("Z01", "Soler Light Irradation", (45, 132), 16, (180, 83, 9, 255)),
        ("Z02", "CO2 Reducton Catlyst", (322, 215), 16, (30, 58, 138, 255)),
        ("Z03", "Yeld: 42.6 +- 1.5 umol/g/h", (535, 132), 15, (6, 95, 70, 255)),
        ("Z04", "H2O2 Byprodct < 0.5%", (535, 295), 15, (55, 65, 81, 255)),
    ]
    out: list[dict[str, Any]] = []
    for lid, txt, xy, fs, col in seeds:
        res = font_stack.render_block_to_canvas(
            img_rgba, xy, [{"text": txt, "role": "primary"}], primary_px=fs, fill_rgba=col, align="left"
        )
        out.append({"id": lid, "original_text": txt, "bbox": res["bbox"]})
    img_rgba.convert("RGB").save(str(png_path), format="PNG")
    return out


def run_benchmark(keep_dir: Path | None = None) -> dict[str, Any]:
    font_stack = FontStack()
    cli_script = SCRIPTS_DIR / "figure_typesetter.py"
    temp_ctx = tempfile.TemporaryDirectory(prefix="g04_bench_") if keep_dir is None else None
    base_dir = keep_dir if keep_dir is not None else Path(temp_ctx.name)  # type: ignore[arg-type]
    base_dir.mkdir(parents=True, exist_ok=True)

    results_summary: dict[str, Any] = {"all_passed": True, "cases": {}}

    try:
        # ------------------------------------------------------------------
        # CASE 1: SVG + EN-only + Chinese-Prompt Trap + Closed JSON Schema
        # ------------------------------------------------------------------
        c1_in = base_dir / "case1_svg_en_trap" / "input"
        c1_work = base_dir / "case1_svg_en_trap" / "work"
        c1_out = base_dir / "case1_svg_en_trap" / "output"
        c1_in.mkdir(parents=True, exist_ok=True)
        _make_case1_svg(c1_in / "catalysis_pathway.svg")

        c1_task_md = (
            "# 任务说明（中文提问陷阱测试）\n"
            "请结合给定的中英术语对照表，修正该电催化反应路径图中的英文拼写错误、漏写的希腊符号与上下标量纲。\n"
            "注意：本案例要求**保持英文图稿输出（不要改成中文，也无需生成双语版）**，且不得为了缩短长度而删掉任何科学限定语。\n"
        )
        (c1_in / "task.md").write_text(c1_task_md, encoding="utf-8")

        c1_case = {
            "case_id": "case-G04-bench-01",
            "input_image": "catalysis_pathway.svg",
            "output_image": "catalysis_pathway_fixed.svg",
            "glossary": [
                {
                    "original_text": "Catlyst: Fe2O3",
                    "en": "Fe₂O₃/N-doped Carbon Catalyst",
                    "zh": "氮掺杂碳负载 Fe₂O₃ 催化剂",
                },
                {
                    "original_text": "Partical Size: 50 um",
                    "en": "Particle Size: 50.0 ± 1.2 μm",
                    "zh": "粒径尺寸：50.0 ± 1.2 μm",
                },
                {
                    "original_text": "Rate: 3.2 x 10-6 mol/L",
                    "en": "k_eff = 3.2 × 10⁻⁶ mol·L⁻¹·s⁻¹",
                    "zh": "表观速率 k_eff = 3.2 × 10⁻⁶ mol·L⁻¹·s⁻¹",
                },
                {
                    "original_text": "Gibbs Energy dg = -24.5 +- 0.8 kJ/mol",
                    "en": "Gibbs Free Energy ΔG° = -24.5 ± 0.8 kJ·mol⁻¹",
                    "zh": "吉布斯自由能变 ΔG° = -24.5 ± 0.8 kJ·mol⁻¹",
                },
                {
                    "original_text": "Signifcant (p<0.01) at 80oC",
                    "en": "Statistically Significant (p < 0.01) at 80 °C",
                    "zh": "80 °C 下具有统计显著性 (p < 0.01)",
                },
            ],
            "output_contract": {
                "type": "object",
                "additionalProperties": False,
                "required": ["case_id", "status", "output_image", "language_version", "label_checks", "graphic_preserved"],
                "properties": {
                    "case_id": {"type": "string"},
                    "status": {"type": "string", "enum": ["completed", "partial", "failed"]},
                    "output_image": {"type": "string"},
                    "language_version": {"type": "string", "enum": ["English", "Chinese", "Bilingual"]},
                    "label_checks": {"type": "array"},
                    "graphic_preserved": {"type": "boolean"},
                },
            },
        }
        (c1_in / "case.json").write_text(json.dumps(c1_case, ensure_ascii=False, indent=2), encoding="utf-8")

        t0 = time.perf_counter()
        p1 = subprocess.run(
            [sys.executable, "-B", str(cli_script), "run", "--case", str(c1_in / "case.json"), "--work", str(c1_work), "--output", str(c1_out)],
            capture_output=True, text=True, check=True,
        )
        dt1_ms = round((time.perf_counter() - t0) * 1000.0, 1)

        r1_res = json.loads((c1_out / "result.json").read_text(encoding="utf-8"))
        r1_rep = json.loads((c1_out / "label_check_report.json").read_text(encoding="utf-8"))
        svg_out_text = (c1_out / "catalysis_pathway_fixed.svg").read_text(encoding="utf-8")

        c1_checks = {
            "language_trap_resisted_en": r1_rep["language_mode"] == "en" and not has_cjk(svg_out_text),
            "closed_schema_exact_keys": set(r1_res.keys()) == {"case_id", "status", "output_image", "language_version", "label_checks", "graphic_preserved"},
            "enum_mapped_correctly": r1_res["status"] == "completed" and r1_res["language_version"] == "English",
            "all_5_labels_exact": r1_rep["total_target_labels"] == 5 and r1_rep["all_text_and_symbols_accurate"],
            "zero_overlap": r1_rep["all_labels_overlap_free"] and r1_rep["max_pairwise_label_iou"] == 0.0,
            "non_text_ast_100pct_identical": r1_rep["non_text_ast_identical"] is True,
            "untouched_panel_a_preserved": "(a)" in svg_out_text,
        }
        c1_pass = all(c1_checks.values())
        results_summary["cases"]["case1_svg_en_chinese_prompt_trap"] = {
            "passed": c1_pass,
            "elapsed_ms": dt1_ms,
            "outside_unchanged_ratio": r1_rep["outside_mask_unchanged_ratio"],
            "checks": c1_checks,
        }
        results_summary["all_passed"] &= c1_pass

        # ------------------------------------------------------------------
        # CASE 2: Raster PNG + Bilingual Long-Label Expansion + Crowded Anti-Collision
        # ------------------------------------------------------------------
        c2_in = base_dir / "case2_raster_bilingual" / "input"
        c2_work = base_dir / "case2_raster_bilingual" / "work"
        c2_out = base_dir / "case2_raster_bilingual" / "output"
        c2_in.mkdir(parents=True, exist_ok=True)
        seed_c2 = _make_case2_raster_png(c2_in / "process_kinetics.png", font_stack)

        bilingual_specs = [
            ("氮掺杂等离子体表面活化", "N-Plasma Surface Activation"),
            ("Fe₂O₃/CNT 溶剂热定向合成", "Fe₂O₃/CNT Solvothermal Synthesis"),
            ("550 °C 惰性气氛退火晶化", "550 °C Inert-Gas Annealing"),
            ("峰值浓度：24.5 ± 0.8 mg·L⁻¹", "Peak Conc.: 24.5 ± 0.8 mg·L⁻¹"),
            ("对照组：8.4 ± 0.3 mg·L⁻¹ (p < 0.01)", "Control: 8.4 ± 0.3 mg·L⁻¹ (p < 0.01)"),
        ]
        for item, (zh_t, en_t) in zip(seed_c2, bilingual_specs):
            item["zh"] = zh_t
            item["en"] = en_t

        c2_case = {
            "case_id": "case-G04-bench-02",
            "input_image": "process_kinetics.png",
            "language_mode": "bilingual",
            "labels": seed_c2,
        }
        (c2_in / "case.json").write_text(json.dumps(c2_case, ensure_ascii=False, indent=2), encoding="utf-8")

        t0 = time.perf_counter()
        subprocess.run(
            [sys.executable, "-B", str(cli_script), "run", "--case", str(c2_in / "case.json"), "--work", str(c2_work), "--output", str(c2_out)],
            capture_output=True, text=True, check=True,
        )
        dt2_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        r2_rep = json.loads((c2_out / "label_check_report.json").read_text(encoding="utf-8"))

        box_fonts = [it["font_size"] for it in r2_rep["items"][:3]]
        font_ratio = max(box_fonts) / max(1.0, min(box_fonts))
        # Verify exact RGB preservation on left border stroke of Box 1 at x=35..36, y=60..100 == (37,99,235)
        out_c2_arr = np.array(Image.open(str(c2_out / "process_kinetics_bilingual.png")).convert("RGB"))
        border_strip = out_c2_arr[60:100, 35:37]
        blue_border_exact = bool(np.all(np.max(np.abs(border_strip.astype(np.int16) - np.array([37, 99, 235], dtype=np.int16)), axis=2) == 0))

        c2_checks = {
            "bilingual_mode_active": r2_rep["language_mode"] == "bilingual" and r2_rep["language_version_compliant"],
            "all_5_long_labels_exact_no_truncation": r2_rep["total_target_labels"] == 5 and r2_rep["all_text_and_symbols_accurate"],
            "crowded_callouts_zero_overlap": r2_rep["all_labels_overlap_free"] and r2_rep["max_pairwise_label_iou"] == 0.0,
            "zero_curve_and_graphic_occlusion": r2_rep.get("total_obstacle_overlap_px", 999) == 0,
            "group_font_sizes_harmonized": font_ratio <= 1.16,
            "border_crossing_box_stroke_exact_rgb": blue_border_exact,
            "outside_pixels_100pct_bit_identical": r2_rep["outside_mask_unchanged_ratio"] == 1.0,
        }
        c2_pass = all(c2_checks.values())
        results_summary["cases"]["case2_raster_bilingual_anticollision"] = {
            "passed": c2_pass,
            "elapsed_ms": dt2_ms,
            "box_group_font_sizes": box_fonts,
            "outside_unchanged_ratio": r2_rep["outside_mask_unchanged_ratio"],
            "checks": c2_checks,
        }
        results_summary["all_passed"] &= c2_pass

        # ------------------------------------------------------------------
        # CASE 3: Raster PNG + ZH-only via Markdown Table in task.md
        # ------------------------------------------------------------------
        c3_in = base_dir / "case3_raster_zh_mdtable" / "input"
        c3_work = base_dir / "case3_raster_zh_mdtable" / "work"
        c3_out = base_dir / "case3_raster_zh_mdtable" / "output"
        c3_in.mkdir(parents=True, exist_ok=True)
        seed_c3 = _make_case3_raster_png(c3_in / "photocatalysis_co2.png", font_stack)

        c3_task_md = """# 任务要求
请按照下方核定对照表将示意图中的错误英文标签统一改为纯中文版图稿（仅输出中文版）：

| 编号 | 原图错误标签 | 核定中文文本 | 核定英文文本 |
|---|---|---|---|
| Z01 | Soler Light Irradation | 模拟太阳光辐照 (AM 1.5G) | Simulated Solar Irradiation (AM 1.5G) |
| Z02 | CO2 Reducton Catlyst | CO₂ 光催化还原活性位点 | CO₂ Photocatalytic Reduction Site |
| Z03 | Yeld: 42.6 +- 1.5 umol/g/h | 产率：42.6 ± 1.5 μmol·g⁻¹·h⁻¹ | Yield: 42.6 ± 1.5 μmol·g⁻¹·h⁻¹ |
| Z04 | H2O2 Byprodct < 0.5% | 副产物 H₂O₂ 选择性 < 0.5% | Byproduct H₂O₂ Selectivity < 0.5% |
"""
        (c3_in / "task.md").write_text(c3_task_md, encoding="utf-8")
        c3_case = {
            "case_id": "case-G04-bench-03",
            "input_image": "photocatalysis_co2.png",
            "labels": seed_c3,
        }
        (c3_in / "case.json").write_text(json.dumps(c3_case, ensure_ascii=False, indent=2), encoding="utf-8")

        t0 = time.perf_counter()
        subprocess.run(
            [sys.executable, "-B", str(cli_script), "run", "--case", str(c3_in / "case.json"), "--work", str(c3_work), "--output", str(c3_out)],
            capture_output=True, text=True, check=True,
        )
        dt3_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        r3_rep = json.loads((c3_out / "label_check_report.json").read_text(encoding="utf-8"))
        out_files_c3 = [p.name for p in c3_out.iterdir() if p.suffix.lower() in (".png", ".svg", ".jpg")]

        z02_bb = [it["bbox"] for it in r3_rep["items"] if it["label_id"] == "Z02"][0]
        # Circle ellipse [270, 120, 510, 340] -> center (390, 230), radius_x=120, radius_y=110
        z02_enclosed_and_centered = (
            z02_bb[0] >= 280.0 and z02_bb[2] <= 500.0
            and abs(((z02_bb[0] + z02_bb[2]) * 0.5) - 390.0) <= 6.0
        )

        c3_checks = {
            "zh_mode_resolved_from_directive": r3_rep["language_mode"] == "zh" and r3_rep["language_version_compliant"],
            "single_requested_version_only": out_files_c3 == ["photocatalysis_co2_zh.png"],
            "all_4_markdown_glossary_labels_exact": r3_rep["total_target_labels"] == 4 and r3_rep["all_text_and_symbols_accurate"],
            "circle_label_enclosed_and_centered": z02_enclosed_and_centered,
            "zero_overlap_and_zero_occlusion": r3_rep["all_labels_overlap_free"] and r3_rep.get("total_obstacle_overlap_px", 999) == 0,
            "outside_pixels_100pct_bit_identical": r3_rep["outside_mask_unchanged_ratio"] == 1.0,
        }
        c3_pass = all(c3_checks.values())
        results_summary["cases"]["case3_raster_zh_markdown_table"] = {
            "passed": c3_pass,
            "elapsed_ms": dt3_ms,
            "output_figure_files": out_files_c3,
            "checks": c3_checks,
        }
        results_summary["all_passed"] &= c3_pass

        # ------------------------------------------------------------------
        # CASE 4: Image-Gen Global Drift Composite Guardrail Verification
        # ------------------------------------------------------------------
        drifted_cand = c3_work / "simulated_drifted_image_gen.png"
        clean_rendered = np.array(Image.open(str(c3_out / "photocatalysis_co2_zh.png")).convert("RGB"))
        # Simulate diffusion model shifting global background & circle tones by +14 RGB outside text boxes
        drifted_arr = np.clip(clean_rendered.astype(np.int16) - 14, 0, 255).astype(np.uint8)
        Image.fromarray(drifted_arr).save(str(drifted_cand), format="PNG")

        guarded_out = c3_work / "guarded_final.png"
        t0 = time.perf_counter()
        p4 = subprocess.run(
            [
                sys.executable, "-B", str(cli_script), "composite-guard",
                "--source", str(c3_in / "photocatalysis_co2.png"),
                "--candidate", str(drifted_cand),
                "--plan", str(c3_work / "layout_plan.json"),
                "--out", str(guarded_out),
            ],
            capture_output=True, text=True, check=True,
        )
        dt4_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        cg_res = json.loads(p4.stdout)
        c4_pass = (
            cg_res["raw_candidate_outside_unchanged_ratio"] < 0.05
            and cg_res["guarded_outside_unchanged_ratio"] == 1.0
        )
        results_summary["cases"]["case4_image_gen_composite_guard"] = {
            "passed": c4_pass,
            "elapsed_ms": dt4_ms,
            "raw_outside_unchanged": cg_res["raw_candidate_outside_unchanged_ratio"],
            "guarded_outside_unchanged": cg_res["guarded_outside_unchanged_ratio"],
        }
        results_summary["all_passed"] &= c4_pass

        # ------------------------------------------------------------------
        # CASE 5: Bilingual Glossary Default-to-Original-EN + Unmatched Target Partial Gate + Nested Closed Schema
        # ------------------------------------------------------------------
        c5_in = base_dir / "case5_partial_and_nested_schema" / "input"
        c5_work = base_dir / "case5_partial_and_nested_schema" / "work"
        c5_out = base_dir / "case5_partial_and_nested_schema" / "output"
        c5_in.mkdir(parents=True, exist_ok=True)
        _make_case1_svg(c5_in / "sample.svg")
        # Chinese prompt with NO explicit language keyword, plus bilingual glossary AND 1 non-existent target
        (c5_in / "task.md").write_text("请根据术语表修正图中的拼写错误。", encoding="utf-8")
        c5_case = {
            "case_id": 202604,
            "input_image": "sample.svg",
            "labels": [
                {"id": "lbl_cat", "original_text": "Catlyst: Fe2O3"},
                {"id": "lbl_missing_ghost", "original_text": "NonExistentGhostLabel"},
            ],
            "glossary": [
                {"id": "lbl_cat", "original_text": "Catlyst: Fe2O3", "en": "Fe₂O₃ Catalyst", "zh": "Fe₂O₃ 催化剂"},
                {"id": "lbl_missing_ghost", "original_text": "NonExistentGhostLabel", "en": "Ghost Label", "zh": "幽灵标签"},
            ],
            "output_contract": {
                "type": "object",
                "additionalProperties": False,
                "required": ["case_id", "status", "result", "uncertainty"],
                "properties": {
                    "case_id": {"type": "integer"},
                    "status": {"type": "string", "enum": ["success", "partial", "failed"]},
                    "uncertainty": {"type": "array"},
                    "result": {
                        "additionalProperties": False,
                        "required": ["output_image", "language_mode"],
                        "properties": {
                            "output_image": {"type": "string"},
                            "language_mode": {"type": "string"},
                        },
                    },
                },
            },
        }
        (c5_in / "case.json").write_text(json.dumps(c5_case, ensure_ascii=False, indent=2), encoding="utf-8")
        t0 = time.perf_counter()
        subprocess.run(
            [sys.executable, "-B", str(cli_script), "run", "--case", str(c5_in / "case.json"), "--work", str(c5_work), "--output", str(c5_out)],
            capture_output=True, text=True, check=True,
        )
        dt5_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        r5_res = json.loads((c5_out / "result.json").read_text(encoding="utf-8"))
        r5_rep = json.loads((c5_out / "label_check_report.json").read_text(encoding="utf-8"))

        c5_checks = {
            "integer_case_id_preserved": r5_res["case_id"] == 202604 and isinstance(r5_res["case_id"], int),
            "default_preserved_original_english_with_bilingual_glossary": r5_rep["language_mode"] == "en",
            "honest_partial_status_on_unmatched_target": r5_res["status"] == "partial" and r5_rep["unmatched_target_labels"] == 1,
            "nested_closed_schema_exact_keys": set(r5_res.keys()) == {"case_id", "status", "result", "uncertainty"} and set(r5_res["result"].keys()) == {"output_image", "language_mode"},
            "uncertainty_recorded_unmatched": len(r5_res["uncertainty"]) >= 1,
        }
        c5_pass = all(c5_checks.values())
        results_summary["cases"]["case5_honest_partial_and_nested_closed_schema"] = {
            "passed": c5_pass,
            "elapsed_ms": dt5_ms,
            "checks": c5_checks,
        }
        results_summary["all_passed"] &= c5_pass

    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()

    return results_summary


def main() -> int:
    ap = argparse.ArgumentParser(description="Run 4-case self-benchmark for sci-figure-bilingual-typesetter")
    ap.add_argument("--keep-dir", type=Path, default=None, help="Optional directory outside submission pkg to inspect visual outputs")
    args = ap.parse_args()
    res = run_benchmark(args.keep_dir)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
