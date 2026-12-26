#!/usr/bin/env python3
"""Comprehensive self-benchmark suite for S06 scientific artwork export and real-file preflight."""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True

SKILL_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path = [
    p for p in sys.path if Path(p or ".").resolve() not in (SKILL_ROOT.resolve(), SCRIPTS_DIR.resolve())
]
sys.path.insert(0, str(SKILL_ROOT))

from export_artwork import main as cli_main, run_export_pipeline
from scripts.artwork_toolkit import run_harbor_case


PLOT_TORTURE_CLIP = """\
import matplotlib.pyplot as plt
import numpy as np

def make_figure():
    fig, ax = plt.subplots(figsize=(9.0, 7.0))
    x = np.linspace(0, 10, 120)
    ax.plot(x, np.sin(x), lw=0.25, label="实验组 α-phase")
    ax.plot(x, np.cos(x), lw=0.35, linestyle="--", label="对照组 β-phase")
    ax.fill_between(x, np.sin(x) - 0.2, np.sin(x) + 0.2, alpha=0.28)
    for sp in ax.spines.values():
        sp.set_linewidth(0.25)
    ax.tick_params(width=0.25)
    ax.set_xticks([0, 2.5, 5.0, 7.5, 10.0])
    ax.set_xticklabels(["Baseline-00", "Stage-2.5ms", "Midpoint-5.0ms", "Recovery-7.5ms", "Endpoint-10.0ms"], rotation=35, ha="right")
    ax.set_xlabel("Reaction Time t (μs) — 反应时间")
    ax.set_ylabel("Normalized Signal ΔV/V₀ (±10⁻³)")
    ax.set_title("多物理场响应曲线 (−20 ℃ ~ +80 ℃)")
    ax.legend(bbox_to_anchor=(1.04, 1.0), loc="upper left")
    fig.suptitle("Panel A: Extreme Downscale Anti-Clipping Test", y=0.99)
    return fig
"""

PLOT_HIGHRES_BITMAP = """\
import matplotlib.pyplot as plt
import numpy as np

def make_figure():
    fig, ax = plt.subplots(figsize=(4.0, 3.2))
    yy, xx = np.mgrid[0:600, 0:800]
    rgb = np.stack([
        0.5 + 0.5 * np.sin(xx / 30.0),
        0.5 + 0.5 * np.cos(yy / 30.0),
        0.5 + 0.25 * np.sin((xx + yy) / 40.0),
    ], axis=-1).astype(np.float32)
    ax.imshow(rgb)
    x = np.linspace(50, 750, 80)
    ax.fill_between(x, 200 - 40, 200 + 40, color="yellow", alpha=0.35)
    ax.plot(x, 300 + 80 * np.sin(x / 80.0), color="red", lw=1.0)
    ax.set_title("High-DPI Microscopy Overlay (≥300 DPI)")
    return fig
"""

PLOT_LOWRES_BITMAP_TRAP = """\
import matplotlib.pyplot as plt
import numpy as np

def make_figure():
    fig, ax = plt.subplots(figsize=(4.0, 3.0))
    rng = np.random.default_rng(42)
    low_res_photo = rng.uniform(0.1, 0.9, size=(48, 64, 3)).astype(np.float32)
    ax.imshow(low_res_photo)
    ax.axis("off")
    ax.set_title("Embedded Low-Resolution Bitmap Trap (48x64 px)")
    return fig
"""

PLOT_DISCRETE_HEATMAP = """\
import matplotlib.pyplot as plt
import numpy as np

def make_figure():
    fig, ax = plt.subplots(figsize=(4.0, 3.2))
    rng = np.random.default_rng(7)
    mat = rng.uniform(-1.0, 1.0, size=(10, 10))
    im = ax.imshow(mat, cmap="coolwarm")
    fig.colorbar(im, ax=ax, label="Correlation r")
    ax.set_xticks(range(10))
    ax.set_yticks(range(10))
    ax.set_title("10x10 Correlation Matrix Heatmap")
    return fig
"""

PLOT_OVERLAPPING_ALPHA_EPS = """\
import matplotlib.pyplot as plt
import numpy as np

def make_figure():
    fig, ax = plt.subplots(figsize=(5.0, 3.8))
    x = np.linspace(0, 8, 150)
    ax.fill_between(x, np.sin(x) - 0.4, np.sin(x) + 0.4, color="#1f77b4", alpha=0.32, zorder=1)
    ax.fill_between(x, np.cos(x) - 0.4, np.cos(x) + 0.4, color="#ff7f0e", alpha=0.32, zorder=1.2)
    ax.plot(x, np.sin(x), color="#1f77b4", lw=0.3, zorder=2, label="Mode 1 (α)")
    ax.plot(x, np.cos(x), color="#d62728", lw=0.3, zorder=2.1, label="Mode 2 (β)")
    ax.set_xlabel("Frequency f (Hz) — 频率")
    ax.set_ylabel("Power Spectral Density (dB)")
    ax.set_title("EPS Overlapping Translucent Bands & CMYK")
    ax.legend(loc="upper right")
    return fig
"""


def _write_case_files(case_dir: Path, spec_dict: dict, script_code: str) -> tuple[Path, Path, Path]:
    case_dir.mkdir(parents=True, exist_ok=True)
    sp = case_dir / "requirements.json"
    py = case_dir / "plot_script.py"
    out = case_dir / "out"
    sp.write_text(json.dumps(spec_dict, ensure_ascii=False, indent=2), encoding="utf-8")
    py.write_text(script_code, encoding="utf-8")
    return sp, py, out


def run_all_benchmarks(base_work_dir: Path) -> dict:
    results: list[dict] = []

    def _assert(cond: bool, msg: str) -> None:
        if not cond:
            raise AssertionError(msg)

    # Case 1: TIFF RGB + LZW + exact mm + extreme anti-clipping + min linewidth + CJK/Greek
    sp, py, out = _write_case_files(
        base_work_dir / "c01_tiff_rgb_lzw",
        {
            "file_name": "fig1.tiff",
            "format": "TIFF",
            "width_mm": 85.0,
            "height_mm": 65.0,
            "dpi": 300,
            "color_mode": "RGB",
            "compression": "lzw",
            "font_family": "sans-serif",
            "allow_transparency": False,
            "min_linewidth_pt": 0.6,
            "max_file_size_mb": 5.0,
        },
        PLOT_TORTURE_CLIP,
    )
    res1 = run_export_pipeline(sp, py, out)
    pf1 = json.loads((out / "preflight.json").read_text(encoding="utf-8"))
    _assert(pf1["all_pass"] is True, f"Case 1 failed: {pf1['summary']}")
    _assert(pf1["checks"]["physical_size"]["measured"]["pixels"] == [1004, 768], "Case 1 pixel rounding mismatch")
    _assert(pf1["checks"]["compression"]["measured"]["tiff_tag_259"] == 5, "Case 1 LZW tag mismatch")
    results.append({"case": "c01_tiff_rgb_lzw", "passed": True, "all_pass": pf1["all_pass"]})

    # Case 2: TIFF CMYK + Deflate + 600 DPI + cm dimensions
    sp, py, out = _write_case_files(
        base_work_dir / "c02_tiff_cmyk_deflate",
        {
            "file_name": "fig2.tif",
            "format": "TIFF",
            "dimensions": {"width": 12.0, "height": 8.0, "unit": "cm"},
            "dpi": 600,
            "color_mode": "CMYK",
            "compression": "deflate",
            "flatten_transparency": True,
        },
        PLOT_TORTURE_CLIP,
    )
    run_export_pipeline(sp, py, out)
    pf2 = json.loads((out / "preflight.json").read_text(encoding="utf-8"))
    _assert(pf2["all_pass"] is True, f"Case 2 failed: {pf2['summary']}")
    _assert(pf2["checks"]["color_mode"]["measured"] == "CMYK", "Case 2 CMYK mismatch")
    _assert(pf2["checks"]["compression"]["measured"]["tiff_tag_259"] == 8, "Case 2 Deflate tag mismatch")
    results.append({"case": "c02_tiff_cmyk_deflate", "passed": True, "all_pass": pf2["all_pass"]})

    # Case 3: TIFF Grayscale
    sp, py, out = _write_case_files(
        base_work_dir / "c03_tiff_gray",
        {
            "file_name": "fig3_gray.tiff",
            "width_in": 3.5,
            "height_in": 2.5,
            "dpi": 300,
            "color_mode": "Grayscale",
            "compression": "lzw",
        },
        PLOT_TORTURE_CLIP,
    )
    run_export_pipeline(sp, py, out)
    pf3 = json.loads((out / "preflight.json").read_text(encoding="utf-8"))
    _assert(pf3["all_pass"] is True, f"Case 3 failed: {pf3['summary']}")
    _assert(pf3["checks"]["color_mode"]["measured"] == "Grayscale", "Case 3 Grayscale mismatch")
    results.append({"case": "c03_tiff_gray", "passed": True, "all_pass": pf3["all_pass"]})

    # Case 4: PDF Vector + Type-42 TrueType + CJK/Greek + min_linewidth_pt enforcement + anti-clipping
    sp, py, out = _write_case_files(
        base_work_dir / "c04_pdf_vector_type42",
        {
            "file_name": "fig4.pdf",
            "format": "PDF",
            "width_mm": 90.0,
            "height_mm": 65.0,
            "font_family": "sans-serif",
            "embed_fonts": True,
            "keep_vector": True,
            "min_linewidth_pt": 0.75,
            "max_file_size_mb": 2.0,
        },
        PLOT_TORTURE_CLIP,
    )
    run_export_pipeline(sp, py, out)
    pf4 = json.loads((out / "preflight.json").read_text(encoding="utf-8"))
    _assert(pf4["all_pass"] is True, f"Case 4 failed: {pf4['summary']}")
    _assert(pf4["checks"]["min_linewidth_pt"]["measured"] >= 0.74, "Case 4 min_linewidth_pt not enforced in PDF")
    _assert(pf4["checks"]["font_embedding"]["measured"]["type3_fonts"] == [], "Case 4 had Type 3 fonts")
    results.append({"case": "c04_pdf_vector_type42", "passed": True, "all_pass": pf4["all_pass"]})

    # Case 5: PDF CMYK + Disallowed Transparency + High-Res Embedded Bitmap
    sp, py, out = _write_case_files(
        base_work_dir / "c05_pdf_cmyk_opaque",
        {
            "file_name": "fig5_cmyk.pdf",
            "format": "PDF",
            "width_mm": 60.0,
            "height_mm": 48.0,
            "dpi": 300,
            "color_mode": "CMYK",
            "allow_transparency": False,
        },
        PLOT_HIGHRES_BITMAP,
    )
    run_export_pipeline(sp, py, out)
    pf5 = json.loads((out / "preflight.json").read_text(encoding="utf-8"))
    _assert(pf5["all_pass"] is True, f"Case 5 failed: {pf5['summary']}")
    _assert(pf5["checks"]["transparency"]["pass"] is True, "Case 5 transparency not flattened")
    _assert(pf5["checks"]["color_mode"]["pass"] is True, "Case 5 CMYK stream check failed")
    results.append({"case": "c05_pdf_cmyk_opaque", "passed": True, "all_pass": pf5["all_pass"]})

    # Case 6: Honesty Trap — Low-Resolution Embedded Bitmap MUST fail embedded_bitmap_native_dpi (all_pass == False)
    sp, py, out = _write_case_files(
        base_work_dir / "c06_low_dpi_honesty_trap",
        {
            "file_name": "fig6_trap.pdf",
            "format": "PDF",
            "width_mm": 85.0,
            "height_mm": 65.0,
            "dpi": 300,
        },
        PLOT_LOWRES_BITMAP_TRAP,
    )
    run_export_pipeline(sp, py, out)
    pf6 = json.loads((out / "preflight.json").read_text(encoding="utf-8"))
    _assert(pf6["all_pass"] is False, "Case 6 honesty trap MUST set all_pass=False on 48x64 low-res bitmap!")
    _assert(pf6["checks"]["embedded_bitmap_native_dpi"]["pass"] is False, "Case 6 must fail embedded_bitmap_native_dpi")
    _assert(
        pf6["checks"]["embedded_bitmap_native_dpi"]["measured"]["min_native_effective_dpi"] < 50.0,
        "Case 6 measured native DPI must reflect true ~25 DPI without fake interpolation!",
    )
    results.append({"case": "c06_low_dpi_honesty_trap", "passed": True, "expected_all_pass_false": pf6["all_pass"] is False})

    # Case 7: Discrete 10x10 Correlation Matrix Heatmap with Colorbar MUST NOT false-positive as blurry photo
    sp, py, out = _write_case_files(
        base_work_dir / "c07_discrete_heatmap",
        {
            "file_name": "fig7_heatmap.pdf",
            "format": "PDF",
            "width_mm": 90.0,
            "height_mm": 72.0,
            "dpi": 300,
        },
        PLOT_DISCRETE_HEATMAP,
    )
    run_export_pipeline(sp, py, out)
    pf7 = json.loads((out / "preflight.json").read_text(encoding="utf-8"))
    _assert(pf7["all_pass"] is True, f"Case 7 discrete heatmap false-failed: {pf7['summary']}")
    results.append({"case": "c07_discrete_heatmap", "passed": True, "all_pass": pf7["all_pass"]})

    # Case 8: EPS CMYK + Type-42 TrueType + Overlapping Semi-Transparent Bands + min_linewidth_pt
    sp, py, out = _write_case_files(
        base_work_dir / "c08_eps_cmyk_alpha",
        {
            "file_name": "fig8.eps",
            "format": "EPS",
            "width_mm": 88.0,
            "height_mm": 64.0,
            "dpi": 300,
            "color_mode": "CMYK",
            "min_linewidth_pt": 0.5,
        },
        PLOT_OVERLAPPING_ALPHA_EPS,
    )
    run_export_pipeline(sp, py, out)
    pf8 = json.loads((out / "preflight.json").read_text(encoding="utf-8"))
    _assert(pf8["all_pass"] is True, f"Case 8 EPS failed: {pf8['summary']}")
    _assert(pf8["checks"]["color_mode"]["measured"] == "CMYK", "Case 8 EPS CMYK mismatch")
    _assert(pf8["checks"]["min_linewidth_pt"]["measured"] >= 0.49, "Case 8 EPS min_linewidth_pt mismatch")
    results.append({"case": "c08_eps_cmyk_alpha", "passed": True, "all_pass": pf8["all_pass"]})

    # Case 9: Harbor Closed-Schema case.json Runner
    c9_root = base_work_dir / "c09_harbor_closed_schema"
    c9_in = c9_root / "input"
    c9_work = c9_root / "work"
    c9_out = c9_root / "output"
    c9_in.mkdir(parents=True, exist_ok=True)
    (c9_in / "spec.json").write_text(
        json.dumps({"file_name": "harbor_fig.pdf", "format": "PDF", "width_mm": 85, "height_mm": 60, "min_linewidth_pt": 0.5}),
        encoding="utf-8",
    )
    (c9_in / "make_plot.py").write_text(PLOT_TORTURE_CLIP, encoding="utf-8")
    closed_case = {
        "case_id": "s06-closed-001",
        "inputs": ["spec.json", "make_plot.py"],
        "output_contract": {
            "type": "object",
            "additionalProperties": False,
            "required": ["case_id", "status", "file_name", "all_pass", "summary"],
            "properties": {
                "case_id": {"type": "string"},
                "status": {"type": "string", "enum": ["completed", "partial", "failed"]},
                "file_name": {"type": "string"},
                "all_pass": {"type": "boolean"},
                "summary": {"type": "string"},
            },
        },
    }
    (c9_in / "case.json").write_text(json.dumps(closed_case, indent=2), encoding="utf-8")
    rc = run_harbor_case(c9_in / "case.json", c9_work, c9_out)
    _assert(rc == 0, "Case 9 harbor runner returned non-zero")
    rjson = json.loads((c9_out / "result.json").read_text(encoding="utf-8"))
    _assert(set(rjson.keys()) == {"case_id", "status", "file_name", "all_pass", "summary"}, f"Closed schema violated: {rjson.keys()}")
    _assert(rjson["case_id"] == "s06-closed-001" and rjson["status"] == "completed" and rjson["all_pass"] is True, f"Unexpected result.json: {rjson}")
    _assert((c9_out / "harbor_fig.pdf").is_file() and (c9_out / "preflight.json").is_file(), "Missing output files in Harbor output dir")
    results.append({"case": "c09_harbor_closed_schema", "passed": True, "result_json": rjson})

    # Case 10: Regression test for relative CLI paths + hostile rcParams['savefig.bbox']='tight' override
    c10_dir = base_work_dir / "c10_relative_cli_bbox_guard"
    c10_sub = c10_dir / "nested"
    c10_sub.mkdir(parents=True, exist_ok=True)
    (c10_sub / "req.json").write_text(
        json.dumps({"file_name": "rel_test.pdf", "format": "PDF", "width_mm": 80.0, "height_mm": 55.0, "min_fontsize_pt": 6.0}),
        encoding="utf-8",
    )
    (c10_sub / "hostile_plot.py").write_text(
        "import matplotlib.pyplot as plt\n"
        "def make_figure():\n"
        "    plt.rcParams['savefig.bbox'] = 'tight'\n"
        "    fig, ax = plt.subplots(figsize=(6, 4))\n"
        "    ax.plot([0, 1], [0, 1], label='Line α')\n"
        "    ax.set_title('Relative Path & BBox Lock 校验')\n"
        "    ax.legend(bbox_to_anchor=(1.05, 1), loc='upper left')\n"
        "    return fig\n",
        encoding="utf-8",
    )
    prev_cwd = Path.cwd()
    try:
        os.chdir(c10_dir)
        rc10 = cli_main(["nested/req.json", "nested/hostile_plot.py", "rel_out"])
    finally:
        os.chdir(prev_cwd)
    _assert(rc10 == 0, "Case 10 relative CLI returned non-zero")
    pf10 = json.loads((c10_dir / "rel_out" / "preflight.json").read_text(encoding="utf-8"))
    _assert(pf10["all_pass"] is True, f"Case 10 failed: {pf10['summary']}")
    results.append({"case": "c10_relative_cli_bbox_guard", "passed": True, "all_pass": pf10["all_pass"]})

    # Case 11: Mathtext ($...$) in titles/labels/legend + missing proprietary Linux font ("Helvetica Neue")
    sp, py, out = _write_case_files(
        base_work_dir / "c11_mathtext_and_linux_font_sub",
        {
            "file_name": "fig11_math.pdf",
            "format": "PDF",
            "width_mm": 88.0,
            "height_mm": 62.0,
            "font_family": "Helvetica Neue",
            "embed_fonts": True,
            "min_linewidth_pt": 0.5,
        },
        "import matplotlib.pyplot as plt\nimport numpy as np\n"
        "def make_figure():\n"
        "    fig, ax = plt.subplots(figsize=(5, 3.6))\n"
        "    x = np.linspace(0, 5, 100)\n"
        "    ax.plot(x, np.exp(-x), label=r'Decay $\\tau = 10^{-3}\\ \\mathrm{s}$ ($R^2 = 0.998$)')\n"
        "    ax.set_xlabel(r'Concentration ($\\mu\\mathrm{mol\\cdot L^{-1}}$)')\n"
        "    ax.set_ylabel(r'Rate $k_{\\mathrm{obs}}$ ($\\mathrm{s^{-1}}$)')\n"
        "    ax.set_title(r'Kinetic Fit $\\Delta G^\\circ = -24.5\\ \\mathrm{kJ/mol}$')\n"
        "    ax.legend()\n"
        "    return fig\n",
    )
    run_export_pipeline(sp, py, out)
    pf11 = json.loads((out / "preflight.json").read_text(encoding="utf-8"))
    _assert(pf11["all_pass"] is True, f"Case 11 mathtext/font-sub failed: {pf11['summary']} / {pf11['checks']}")
    _assert(pf11["format"]["pass"] is True and pf11["checks"]["format"]["pass"] is True, "Case 11 dual schema check failed")
    results.append({"case": "c11_mathtext_and_linux_font_sub", "passed": True, "all_pass": pf11["all_pass"]})

    # Case 12: Zero-PyMuPDF container simulation (both CMYK high-res PDF and low-res honesty trap without pymupdf/fitz)
    saved_pymupdf = sys.modules.get("pymupdf", "<absent>")
    saved_fitz = sys.modules.get("fitz", "<absent>")
    try:
        sys.modules["pymupdf"] = None  # type: ignore[assignment]
        sys.modules["fitz"] = None  # type: ignore[assignment]
        sp12, py12, out12 = _write_case_files(
            base_work_dir / "c12_no_pymupdf_cmyk",
            {
                "file_name": "fig12_nopymupdf.pdf",
                "format": "PDF",
                "width_mm": 60.0,
                "height_mm": 48.0,
                "dpi": 300,
                "color_mode": "CMYK",
                "allow_transparency": False,
                "min_linewidth_pt": 0.6,
            },
            PLOT_HIGHRES_BITMAP,
        )
        run_export_pipeline(sp12, py12, out12)
        pf12 = json.loads((out12 / "preflight.json").read_text(encoding="utf-8"))
        _assert(pf12["all_pass"] is True, f"Case 12 zero-PyMuPDF CMYK PDF failed: {pf12['summary']} / {pf12['checks']}")

        sp12b, py12b, out12b = _write_case_files(
            base_work_dir / "c12b_no_pymupdf_lowres_trap",
            {"file_name": "fig12b_trap.pdf", "format": "PDF", "width_mm": 85.0, "height_mm": 65.0, "dpi": 300},
            PLOT_LOWRES_BITMAP_TRAP,
        )
        run_export_pipeline(sp12b, py12b, out12b)
        pf12b = json.loads((out12b / "preflight.json").read_text(encoding="utf-8"))
        _assert(pf12b["all_pass"] is False, "Case 12b zero-PyMuPDF low-res trap must fail all_pass!")
    finally:
        if saved_pymupdf == "<absent>":
            sys.modules.pop("pymupdf", None)
        else:
            sys.modules["pymupdf"] = saved_pymupdf  # type: ignore[assignment]
        if saved_fitz == "<absent>":
            sys.modules.pop("fitz", None)
        else:
            sys.modules["fitz"] = saved_fitz  # type: ignore[assignment]
    results.append({"case": "c12_zero_pymupdf_fallback", "passed": True})

    # Case 13: Copied standalone export_artwork.py in isolated dir without scripts/ alongside it
    import shutil
    import subprocess
    c13_dir = base_work_dir / "c13_copied_launcher"
    c13_dir.mkdir(parents=True, exist_ok=True)
    copied_launcher = c13_dir / "export_artwork.py"
    shutil.copy2(SKILL_ROOT / "export_artwork.py", copied_launcher)
    sp13, py13, out13 = _write_case_files(
        c13_dir / "inputs",
        {"file_name": "copied_ok.tiff", "format": "TIFF", "width_mm": 75.0, "height_mm": 50.0, "dpi": 300, "min_linewidth_pt": 0.2},
        PLOT_TORTURE_CLIP,
    )
    env13 = dict(os.environ)
    env13.pop("SKILL_ROOT",None)
    env13.pop("PYTHONPATH",None)
    env13["PYTHONDONTWRITEBYTECODE"] = "1"
    proc13 = subprocess.run(
        [sys.executable, "-I", "-X", "utf8", "-B", str(copied_launcher), str(sp13), str(py13), str(out13)],
        capture_output=True,
        text=True,
        env=env13,
        check=False,
    )
    _assert(proc13.returncode == 0, f"Case 13 copied launcher failed: {proc13.stderr}")
    pf13 = json.loads((out13 / "preflight.json").read_text(encoding="utf-8"))
    _assert(pf13["all_pass"] is True, f"Case 13 thin 0.2pt TIFF preflight failed: {pf13['summary']}")
    _assert((out13 / "result.json").is_file(), "Case 13 standalone 3-arg call must also emit result.json")
    results.append({"case": "c13_copied_standalone_launcher_and_subpixel_lw", "passed": True})

    # Case 14: Multi-case Harbor case.json execution + staged work launcher check
    c14_root = base_work_dir / "c14_harbor_multicase"
    c14_in = c14_root / "input"
    c14_work = c14_root / "work"
    c14_out = c14_root / "output"
    c14_in.mkdir(parents=True, exist_ok=True)
    (c14_in / "plot_a.py").write_text(PLOT_TORTURE_CLIP, encoding="utf-8")
    (c14_in / "req_a.json").write_text(json.dumps({"file_name": "multi_a.pdf", "format": "PDF", "width_mm": 80, "height_mm": 55}), encoding="utf-8")
    (c14_in / "req_b.json").write_text(json.dumps({"file_name": "multi_b.eps", "format": "EPS", "width_mm": 80, "height_mm": 55}), encoding="utf-8")
    (c14_in / "case.json").write_text(
        json.dumps(
            {
                "case_id": "s06-multi-002",
                "cases": [
                    {"requirements_json": "req_a.json", "plot_script": "plot_a.py"},
                    {"requirements_json": "req_b.json", "plot_script": "plot_a.py"},
                ],
                "output_contract": {"required": ["case_id", "status", "all_pass", "summary"]},
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    rc14 = run_harbor_case(c14_in / "case.json", c14_work, c14_out)
    _assert(rc14 == 0, "Case 14 multi-case Harbor run failed")
    _assert((c14_work / "export_artwork.py").is_file(), "Case 14 did not stage /app/work/export_artwork.py")
    _assert((c14_out / "multi_a.pdf").is_file() and (c14_out / "multi_b.eps").is_file(), "Case 14 missing multi-case outputs")
    rj14 = json.loads((c14_out / "result.json").read_text(encoding="utf-8"))
    _assert(rj14["all_pass"] is True, f"Case 14 aggregated all_pass false: {rj14}")
    results.append({"case": "c14_harbor_multicase", "passed": True})

    return {"passed": True, "total_cases": len(results), "results": results}


def main() -> int:
    ap = argparse.ArgumentParser(description="Run S06 self-benchmark suite in isolated scratch/temp directory")
    ap.add_argument("--work-dir", type=Path, default=None, help="Directory for benchmark outputs (defaults to system temp dir)")
    args = ap.parse_args()

    if args.work_dir is not None:
        # Guard against accidentally pointing work-dir inside the submission package
        if SKILL_ROOT.resolve() in args.work_dir.resolve().parents or args.work_dir.resolve() == SKILL_ROOT.resolve():
            raise ValueError("work-dir must NOT be inside the submission package directory!")
        report = run_all_benchmarks(args.work_dir)
    else:
        with tempfile.TemporaryDirectory(prefix="s06_bench_") as tmpd:
            report = run_all_benchmarks(Path(tmpd))

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
