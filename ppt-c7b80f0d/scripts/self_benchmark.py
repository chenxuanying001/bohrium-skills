#!/usr/bin/env python3
"""Comprehensive v3.0 End-to-End & Release Regression Suite for `paper-to-academic-slides`.

Materializes synthetic multi-column scientific PDFs (including borderless tables, multi-panel figures,
negative metrics `-12.0 ms`, scientific notation `-3.4e-4`, and multi-document colliding `Fig. 1`),
multi-master 16:9 templates, and rich 4:3 starting decks (cropped images, nested `<p:grpSp>` groups,
native PowerPoint `Chart` + `.xlsx` workbooks, unequal-width merged tables, custom shows, and internal
slide hyperlinks) in an OS temporary directory outside the pure-text submission package.

Tests all 5 release suites (P0 #1–#4 & P1 #5–#7):
1. `suite_1_py310_compat_and_preflight_validator`: Python 3.10 f-string AST/tokenizer scan across all
   scripts (+ negative injection test), `self-check` full runtime module import, strict plan validation
   (`True`/`False`/`"8"`/`8.9`, null slide, duplicate retention, ordinal mismatch, exact+conflicting
   range, advisory suggestion vs author count, create-once draft preservation, checkpoint-before-arg-fail).
2. `suite_2_pdf_template_composed_contract_and_patch_safety`: 8-slide build with root `$ref` + `$defs`,
   escaped JSON Pointer (`~0`/`~1`), status-discriminated `oneOf`, `allOf` intersection, overlapping
   `properties` + `patternProperties`, nested closed locator arrays, `>20` array required-field check,
   honest boolean coercion (`"false"` -> `False`), `deck_title` / `task_mode` / geometry-PDF isolation,
   rejected invalid patch preserving prior valid `result.json`, status-spoof blocking, and persistent
   prose surviving rebuilds.
3. `suite_3_multimaster_4x3_to_16x9_opc_migration_and_edits`: 4:3 -> 2-master 16:9 migration asserting
   `< 0.5%` cropped-image aspect-ratio distortion, `source_shape_to_dest_map` grouped-child edit,
   native `Chart` + `.xlsx` preservation (+ tampered chart datum rejection!), unequal-width merged
   table, internal slide link remapping/stripping, custom-show cleanup, `bullets: []` non-clearing,
   `replace_target_shape_id` visual replacement, and `requested_operation`/`executed_operation` audit.
4. `suite_4_discovery_multicolumn_occurrence_and_short_talk`: Same-basename `paper.pdf` + colliding
   `Fig. 1` disambiguation (`doc_01`/`doc_02`), missing declared template blocking decoy PPTX,
   Unicode/space prose filename, compound `1h 15m` & negative `-10 min` duration parsing, borderless
   table + multi-panel figure extraction, same-number/wrong-metric & wrong-document rejection, 4-slide
   short-talk empirical result slot reservation + exact integer seconds, and numbered `overview_grid.png`
   + `flagged_crops/` generation.
5. `suite_5_encrypted_and_unreadable_scanned_guards`: AES-256 encrypted PDF and zero-text scanned PDF
   without OCR both degrade cleanly to `unverifiable` without fabricating text or claiming `ok`.
"""
from __future__ import annotations

import argparse
import copy
import io
import json
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lxml import etree
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.enum.shapes import MSO_AUTO_SHAPE_TYPE, MSO_SHAPE_TYPE
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz  # type: ignore

from contract_guard import (
    _find_unresolved_recursive,
    discover_presentation_inputs,
    finalize_result,
    inspect_case_contract,
)
from paper_extractor import extract_paper_bundle
from ppt_toolkit import (
    _coerce_honest_bool,
    run_pipeline,
    verify_python310_fstring_compatibility,
)
from render_and_audit import audit_deck_and_evidence, render_and_audit_pipeline
from template_and_deck_builder import (
    generate_baseline_deck_spec,
    inspect_pptx_file,
    load_and_validate_deck_spec,
    resolve_shape_bbox,
    verify_saved_pptx_integrity,
)


def _create_synthetic_2col_paper_pdf(pdf_path: Path, include_borderless_and_multipanel: bool = True) -> None:
    """Create a 3-page 2-column scientific PDF with multi-panel Fig. 1, Fig. 2, Table 1, borderless Table 2, and signed/scientific metrics."""
    doc = fitz.open()

    # Page 1: Spanning Title/Abstract + uneven 2-column Introduction & Method with multi-panel Fig. 1(a)(b)
    p1 = doc.new_page(width=595, height=842)
    p1.insert_textbox(
        fitz.Rect(45, 36, 550, 88),
        "Dual-Channel Sparse Attention for Low-Latency Scientific Long-Context Inference",
        fontname="helv", fontsize=15.5,
    )
    p1.insert_textbox(fitz.Rect(45, 92, 550, 112), "Abstract", fontname="helv", fontsize=11)
    p1.insert_textbox(
        fitz.Rect(45, 112, 550, 192),
        "Long-sequence scientific modeling suffers from quadratic attention memory bottlenecks. "
        "We propose Dual-Channel Sparse Attention (DCSA), combining local sliding-window tokens with "
        "strided spectral landmarks. Across 48 benchmark tasks (n = 48), DCSA reduces end-to-end inference "
        "latency by 38.4% (from 62.5 ms to 38.5 ms, net latency delta -24.0 ms; router step delta -12.0 ms) "
        "while reaching 94.2% ± 0.4% accuracy (95% CI [93.8, 94.6], p < 0.01) with drift -3.4e-4.",
        fontname="helv", fontsize=9.2,
    )
    p1.insert_textbox(fitz.Rect(45, 204, 280, 224), "1. Introduction", fontname="helv", fontsize=11)
    p1.insert_textbox(
        fitz.Rect(45, 226, 280, 440),
        "Transformer architectures encounter severe latency growth above 32k context tokens. "
        "Prior work by Lin et al. [12] reported 88.7% accuracy at 74.0 ms latency using static block pruning, "
        "leaving a substantial accuracy gap under streaming memory budgets of 16 GB. "
        "Our objective is to preserve global scientific dependency fidelity without exceeding 40.0 ms latency.",
        fontname="helv", fontsize=9.1,
    )
    p1.insert_textbox(fitz.Rect(308, 204, 550, 224), "2. Proposed Method", fontname="helv", fontsize=11)
    p1.insert_textbox(
        fitz.Rect(308, 226, 550, 332),
        "DCSA partitions each attention layer into a high-resolution local window (w = 512) and a "
        "landmark router with residual drift -3.4e-4. Kernel fusion trims router step time by -12.0 ms. "
        "The routing score obeys Eq. (1):",
        fontname="helv", fontsize=8.9,
    )
    p1.insert_textbox(
        fitz.Rect(312, 335, 546, 364),
        "S_ij = softmax( Q_i K_j^T / sqrt(d) - lambda * D_ij )   (1)",
        fontname="helv", fontsize=9.0,
    )
    # Multi-panel schematic Fig. 1: Panel (a) and separated Panel (b) above staggered caption
    p1.draw_rect(fitz.Rect(312, 380, 422, 488), color=(0.15, 0.30, 0.55), fill=(0.94, 0.97, 1.0), width=1.1)
    p1.insert_textbox(fitz.Rect(320, 405, 415, 470), "(a) Local Window\nChannel (w=512)", fontname="helv", fontsize=8.3)
    p1.draw_rect(fitz.Rect(436, 380, 546, 488), color=(0.12, 0.48, 0.34), fill=(0.92, 0.98, 0.95), width=1.1)
    p1.insert_textbox(fitz.Rect(444, 405, 540, 470), "(b) Spectral Router\nLandmark Stream", fontname="helv", fontsize=8.3)
    p1.draw_line(fitz.Point(422, 434), fitz.Point(436, 434), color=(0.2, 0.2, 0.2), width=1.4)
    p1.insert_textbox(
        fitz.Rect(308, 496, 550, 552),
        "Fig. 1: Overall schematic architecture of the Dual-Channel Sparse Attention pipeline: "
        "(a) local window branch and (b) spectral router workflow.",
        fontname="helv", fontsize=8.6,
    )

    # Page 2: Experimental Setup, Fig. 2 Empirical Plot, Ruled Table 1 & Borderless Table 2
    p2 = doc.new_page(width=595, height=842)
    p2.insert_textbox(fitz.Rect(45, 38, 280, 58), "3. Experimental Setup", fontname="helv", fontsize=11)
    p2.insert_textbox(
        fitz.Rect(45, 60, 280, 195),
        "All models are evaluated on A100 GPUs (16 GB cap, batch size=8, n = 48 tasks). "
        "We compare DCSA against Full Attention and Static Pruning [12] across sequence lengths up to 64k tokens.",
        fontname="helv", fontsize=9.0,
    )
    p2.insert_textbox(fitz.Rect(45, 202, 280, 222), "4. Results and Ablation", fontname="helv", fontsize=11)
    p2.insert_textbox(
        fitz.Rect(45, 225, 280, 395),
        "As shown in Fig. 2, DCSA achieves 94.2% ± 0.4% accuracy at 38.5 ms latency, outperforming "
        "Static Pruning [12] at 88.7% accuracy (p < 0.01) while reducing latency by 38.4% (-24.0 ms total, "
        "-12.0 ms router gain) relative to Full Attention at 62.5 ms. Removing spectral landmarks in Table 1 "
        "drops accuracy to 90.8%, confirming both channels are indispensable.",
        fontname="helv", fontsize=8.9,
    )

    fig2_rect = fitz.Rect(312, 48, 546, 215)
    p2.draw_rect(fig2_rect, color=(0.3, 0.3, 0.3), fill=(0.99, 0.99, 1.0), width=1.0)
    bars = [("Full", 62.5, (0.55, 0.60, 0.68)), ("Lin[12]", 74.0, (0.78, 0.48, 0.32)), ("DCSA", 38.5, (0.14, 0.42, 0.74))]
    for idx, (lbl, val, col) in enumerate(bars):
        bx0 = 342 + idx * 62
        bh = val * 1.5
        by0 = 192 - bh
        p2.draw_rect(fitz.Rect(bx0, by0, bx0 + 36, 192), color=col, fill=col, width=0.8)
        p2.insert_textbox(fitz.Rect(bx0 - 4, by0 - 15, bx0 + 44, by0), f"{val}ms", fontname="helv", fontsize=8.0)
        p2.insert_textbox(fitz.Rect(bx0 - 4, 194, bx0 + 44, 210), lbl, fontname="helv", fontsize=8.0)
    p2.insert_textbox(
        fitz.Rect(308, 222, 550, 274),
        "Fig. 2: Measured end-to-end latency (ms) and accuracy comparison across n = 48 tasks (mean ± SD, p < 0.01).",
        fontname="helv", fontsize=8.6,
    )

    p2.insert_textbox(
        fitz.Rect(45, 412, 545, 436),
        "Table 1: Quantitative comparison of accuracy (%), latency (ms), and peak memory (GB) at 64k context.",
        fontname="helv", fontsize=8.9,
    )
    t_rows = [
        ["Method", "Accuracy (%)", "Latency (ms)", "Memory (GB)"],
        ["Full Attention", "94.5 ± 0.3", "62.5", "24.8"],
        ["Cached Full Baseline", "94.4 ± 0.3", "62.5", "22.1"],
        ["Static Pruning [12]", "88.7 ± 0.6", "74.0", "14.2"],
        ["DCSA w/o Landmarks", "90.8 ± 0.5", "35.1", "11.6"],
        ["DCSA (Ours)", "94.2 ± 0.4", "38.5", "12.4"],
    ]
    tx0, ty0, cw, rh = 45.0, 440.0, 125.0, 22.0
    for r_i, row in enumerate(t_rows):
        for c_i, val in enumerate(row):
            crect = fitz.Rect(tx0 + c_i * cw, ty0 + r_i * rh, tx0 + (c_i + 1) * cw, ty0 + (r_i + 1) * rh)
            p2.draw_rect(crect, color=(0.25, 0.30, 0.38), fill=(0.93, 0.96, 1.0) if r_i == 0 else (1, 1, 1), width=0.7)
            p2.insert_textbox(fitz.Rect(crect.x0 + 4, crect.y0 + 4, crect.x1 - 4, crect.y1 - 2), val, fontname="helv", fontsize=8.5)

    if include_borderless_and_multipanel:
        # Borderless whitespace-aligned Table 2 (zero cell rectangles, testing _extract_borderless_table_from_page!)
        p2.insert_textbox(
            fitz.Rect(45, 602, 545, 624),
            "Table 2: Hardware sampling rate and kernel step delta under streaming 64k workloads.",
            fontname="helv", fontsize=8.9,
        )
        b_rows = [
            ("Variant", "Sampling (Hz)", "StepDelta (ms)", "Drift"),
            ("Baseline-Stream", "125.0", "0.0", "1.2e-3"),
            ("DCSA-Fused", "250.0", "-12.0", "-3.4e-4"),
        ]
        col_x = [48.0, 195.0, 325.0, 455.0]
        for r_idx, brow in enumerate(b_rows):
            yy = 630.0 + r_idx * 20.0
            for c_idx, cell_txt in enumerate(brow):
                p2.insert_text((col_x[c_idx], yy + 12.0), cell_txt, fontname="helv", fontsize=8.6)

    # Page 3: Limitations & Conclusion
    p3 = doc.new_page(width=595, height=842)
    p3.insert_textbox(fitz.Rect(45, 45, 545, 68), "5. Limitations", fontname="helv", fontsize=11)
    p3.insert_textbox(
        fitz.Rect(45, 72, 545, 165),
        "DCSA assumes piecewise smooth spectral landmark decay; on adversarial random-permutation bitstreams, "
        "routing overhead adds 4.2 ms and accuracy gain narrows to 1.1%. Evaluation is limited to single-node GPUs.",
        fontname="helv", fontsize=9.4,
    )
    p3.insert_textbox(fitz.Rect(45, 180, 545, 202), "6. Conclusion", fontname="helv", fontsize=11)
    p3.insert_textbox(
        fitz.Rect(45, 206, 545, 295),
        "Dual-Channel Sparse Attention delivers 94.2% ± 0.4% accuracy with 38.5 ms latency (-12.0 ms router step delta) "
        "and 12.4 GB peak memory at 64k context length, providing a practical backbone for scientific reasoning.",
        fontname="helv", fontsize=9.4,
    )

    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(pdf_path))
    doc.close()


def _create_companion_paper_pdf_with_colliding_fig1(pdf_path: Path) -> None:
    """Second paper sharing basename `paper.pdf` and `Fig. 1` (empirical `51.2 ms` result) to test `doc_02::Fig. 1`."""
    doc = fitz.open()
    p1 = doc.new_page(width=595, height=842)
    p1.insert_textbox(fitz.Rect(45, 40, 545, 84), "Companion Benchmark: Cross-Node Token Compression", fontname="helv", fontsize=15)
    p1.insert_textbox(fitz.Rect(45, 95, 545, 116), "1. Empirical Measurements", fontname="helv", fontsize=11)
    p1.insert_textbox(
        fitz.Rect(45, 120, 545, 200),
        "In multi-node packet tests (n = 24), Cross-Node Compression achieves 51.2 ms median latency and 91.6% accuracy.",
        fontname="helv", fontsize=9.5,
    )
    p1.draw_rect(fitz.Rect(120, 220, 460, 360), color=(0.2, 0.3, 0.5), fill=(0.96, 0.98, 1.0), width=1.0)
    p1.draw_rect(fitz.Rect(180, 260, 250, 340), color=(0.2, 0.5, 0.7), fill=(0.2, 0.5, 0.7), width=0.8)
    p1.insert_textbox(fitz.Rect(180, 240, 260, 258), "51.2 ms", fontname="helv", fontsize=9.0)
    p1.insert_textbox(
        fitz.Rect(100, 368, 480, 410),
        "Fig. 1: Measured multi-node latency (51.2 ms) across n = 24 cluster runs.",
        fontname="helv", fontsize=9.0,
    )
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(pdf_path))
    doc.close()


def _declare_ea_font_on_master_theme(master: Any, ea_typeface: str) -> None:
    """Declare an East Asian (`<a:ea>`) typeface in a slide master's theme XML so inherited CJK fonts are valid."""
    for rel in master.part.rels.values():
        if "theme" in str(rel.reltype) and hasattr(rel.target_part, "blob"):
            t_root = etree.fromstring(rel.target_part.blob)
            for tag in ("majorFont", "minorFont"):
                for f_node in t_root.xpath(f".//*[local-name()='{tag}']"):
                    for ea in f_node.xpath("./*[local-name()='ea']"):
                        ea.set("typeface", ea_typeface)
            rel.target_part._blob = etree.tostring(t_root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _create_widescreen_template_with_samples(tmpl_path: Path, multi_master: bool = False) -> None:
    """Create a 16:9 template with sample slides, declared `<a:ea>` fonts, and optional second SlideMaster."""
    prs = Presentation()
    old_w = int(prs.slide_width)
    new_w = int(Inches(13.333))
    new_h = int(Inches(7.5))
    sx = float(new_w) / float(old_w)
    prs.slide_width = new_w
    prs.slide_height = new_h
    for master in prs.slide_masters:
        _declare_ea_font_on_master_theme(master, "Microsoft YaHei")
        for mph in master.placeholders:
            if mph._element.spPr.xfrm is not None:
                mx, my, mw, mh = int(mph.left or 0), int(mph.top or 0), int(mph.width or 0), int(mph.height or 0)
                mph.left, mph.top, mph.width, mph.height = int(mx * sx), my, int(mw * sx), mh
    for lay in prs.slide_layouts:
        for ph in lay.placeholders:
            if ph._element.spPr.xfrm is not None:
                px, py, pw, ph_h = resolve_shape_bbox(ph, lay, old_w, new_h)
                ph.left, ph.top, ph.width, ph.height = int(px * sx), py, int(pw * sx), ph_h

    if multi_master:
        # Clone SlideMaster 0 into a second SlideMaster (`/ppt/slideMasters/slideMaster2.xml`) with colliding layout names!
        from pptx.opc.package import XmlPart
        from pptx.opc.packuri import PackURI

        m0_part = prs.slide_masters[0].part
        m1_part = XmlPart.load(
            PackURI("/ppt/slideMasters/slideMaster2.xml"),
            m0_part.content_type,
            prs.part.package,
            etree.tostring(copy.deepcopy(m0_part._element), xml_declaration=True, encoding="UTF-8", standalone=True),
        )
        # Copy non-layout relationships (e.g. theme) and clone one colliding layout (`Title Only`) under master 2
        new_sld_layout_id_lst = m1_part._element.find(qn("p:sldLayoutIdLst"))
        if new_sld_layout_id_lst is not None:
            for child in list(new_sld_layout_id_lst):
                new_sld_layout_id_lst.remove(child)

        for r in m0_part.rels.values():
            if "slideLayout" not in str(r.reltype):
                if "theme" in str(r.reltype):
                    th_part = XmlPart.load(
                        PackURI("/ppt/theme/theme2.xml"),
                        r.target_part.content_type,
                        prs.part.package,
                        r.target_part.blob,
                    )
                    t_root = etree.fromstring(th_part.blob)
                    for ea in t_root.xpath(".//*[local-name()='ea']"):
                        ea.set("typeface", "SimHei")
                    th_part._blob = etree.tostring(t_root, xml_declaration=True, encoding="UTF-8", standalone=True)
                    m1_part.relate_to(th_part, r.reltype)
                else:
                    m1_part.relate_to(r.target_part, r.reltype)

        src_lay_part = prs.slide_masters[0].slide_layouts[5].part  # "Title Only"
        lay2_part = XmlPart.load(
            PackURI("/ppt/slideLayouts/slideLayout20.xml"),
            src_lay_part.content_type,
            prs.part.package,
            etree.tostring(copy.deepcopy(src_lay_part._element), xml_declaration=True, encoding="UTF-8", standalone=True),
        )
        lay2_part.relate_to(m1_part, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster")
        l_rid = m1_part.relate_to(lay2_part, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout")
        if new_sld_layout_id_lst is not None:
            el = etree.SubElement(new_sld_layout_id_lst, qn("p:sldLayoutId"))
            el.set("id", "2147483799")
            el.set(qn("r:id"), l_rid)

        m_rid = prs.part.relate_to(m1_part, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster")
        m_id_lst = prs.part._element.find(qn("p:sldMasterIdLst"))
        if m_id_lst is not None:
            mel = etree.SubElement(m_id_lst, qn("p:sldMasterId"))
            mel.set("id", "2147483798")
            mel.set(qn("r:id"), m_rid)

    s0 = prs.slides.add_slide(prs.slide_layouts[0])
    s0.shapes.title.text = "Click to add title (Template Sample)"
    s1 = prs.slides.add_slide(prs.slide_layouts[1])
    s1.shapes.title.text = "Lorem ipsum sample layout"
    tmpl_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(tmpl_path))


def _make_sample_png_bytes(width: int = 360, height: int = 200, label: str = "Plot") -> bytes:
    im = Image.new("RGB", (width, height), (240, 246, 255))
    dr = ImageDraw.Draw(im)
    dr.rectangle([8, 8, width - 9, height - 9], outline=(30, 64, 175), width=3)
    dr.rectangle([36, 60, 110, height - 28], fill=(37, 99, 235))
    dr.rectangle([140, 95, 214, height - 28], fill=(16, 185, 129))
    dr.text((24, 22), label, fill=(15, 23, 42))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _create_rich_4x3_starting_deck_for_v3(deck_path: Path) -> dict[str, int]:
    """Create a 4:3 starting deck with inherited EA font, cropped image, nested group, chart+xlsx, unequal merged table, internal links, and custom show."""
    prs = Presentation()  # 10" x 7.5" (4:3)
    for m in prs.slide_masters:
        _declare_ea_font_on_master_theme(m, "Microsoft YaHei")

    # Slide 1: Cover
    s1 = prs.slides.add_slide(prs.slide_layouts[0])
    s1.shapes.title.text = "Draft 4:3 Cover"
    if len(s1.placeholders) > 1:
        s1.placeholders[1].text = "Initial 4:3 Subtitle"

    # Slide 2: Curated dashboard (`keep`) with cropped image, nested group, chart+xlsx, unequal merged table, CJK text, and internal slide links
    s2 = prs.slides.add_slide(prs.slide_layouts[5])  # Title Only
    s2.shapes.title.text = "实测看板：DCSA 将 64k 延迟由 62.5 ms 降至 38.5 ms（94.2% 准确率）"

    chart_data = CategoryChartData()
    chart_data.categories = ["Full Attn", "Lin [12]", "DCSA"]
    chart_data.add_series("Latency (ms)", (62.5, 74.0, 38.5))
    c_frame = s2.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(0.4), Inches(1.35), Inches(4.1), Inches(2.6), chart_data)
    c_frame.chart.has_title = True
    c_frame.chart.chart_title.text_frame.text = "64k Latency (ms)"

    # Cropped raster image (`crop_left=0.10, crop_right=0.10` -> effective pixel AR = (360*0.8)/200 = 1.44 -> width 2.88", height 2.00")
    pic_stream = io.BytesIO(_make_sample_png_bytes(360, 200, "Cropped Benchmark"))
    pic_shp = s2.shapes.add_picture(pic_stream, Inches(0.4), Inches(4.15), width=Inches(2.88), height=Inches(2.00))
    pic_shp.crop_left = 0.10
    pic_shp.crop_right = 0.10

    # Nested `<p:grpSp>` group diagram
    outer_grp = s2.shapes.add_group_shape()
    b1 = outer_grp.shapes.add_shape(MSO_AUTO_SHAPE_TYPE.ROUNDED_RECTANGLE, Inches(4.8), Inches(1.35), Inches(2.1), Inches(0.95))
    b1.text_frame.text = "局部窗口 w = 512"
    b1.text_frame.paragraphs[0].runs[0].font.size = Pt(11)
    inner_grp = outer_grp.shapes.add_group_shape()
    b2 = inner_grp.shapes.add_shape(MSO_AUTO_SHAPE_TYPE.ROUNDED_RECTANGLE, Inches(7.15), Inches(1.35), Inches(2.35), Inches(0.95))
    b2.text_frame.text = "谱地标路由 -12.0 ms"
    b2.text_frame.paragraphs[0].runs[0].font.size = Pt(11)

    # Unequal-width merged-cell table (`2.3" + 1.2" + 1.1" = 4.6"`)
    t_shp = s2.shapes.add_table(3, 3, Inches(4.8), Inches(2.55), Inches(4.6), Inches(1.75))
    tbl = t_shp.table
    tbl.columns[0].width = Inches(2.3)
    tbl.columns[1].width = Inches(1.2)
    tbl.columns[2].width = Inches(1.1)
    tbl.cell(0, 0).merge(tbl.cell(0, 1))
    tbl.cell(0, 0).text = "Method & Accuracy (%)"
    tbl.cell(0, 2).text = "Memory (GB)"
    tbl.cell(1, 0).text = "Full Attention"
    tbl.cell(1, 1).text = "94.5%"
    tbl.cell(1, 2).text = "24.8"
    tbl.cell(2, 0).text = "DCSA (Ours)"
    tbl.cell(2, 1).text = "94.2%"
    tbl.cell(2, 2).text = "12.4"

    # Slide 3: Dead slide (will NOT be retained, used to test internal hyperlink stripping & custom-show cleanup!)
    s3_dead = prs.slides.add_slide(prs.slide_layouts[5])
    s3_dead.shapes.title.text = "Obsolete Draft Appendix Slide To Drop"

    # Add two internal slide links on Slide 2: one to retained Slide 1, one to dropped Slide 3
    nav_kept = s2.shapes.add_textbox(Inches(4.8), Inches(4.55), Inches(2.1), Inches(0.45))
    r_k = nav_kept.text_frame.paragraphs[0].add_run()
    r_k.text = "Back to Cover"
    r_k.font.size = Pt(10.5)
    rid_to_s1 = s2.part.relate_to(s1.part, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide")
    hlink_1 = etree.SubElement(r_k._r.get_or_add_rPr(), qn("a:hlinkClick"))
    hlink_1.set(qn("r:id"), rid_to_s1)
    hlink_1.set("action", "ppaction://hlinksldjump")

    nav_dead = s2.shapes.add_textbox(Inches(7.1), Inches(4.55), Inches(2.3), Inches(0.45))
    r_d = nav_dead.text_frame.paragraphs[0].add_run()
    r_d.text = "Old Appendix Link"
    r_d.font.size = Pt(10.5)
    rid_to_s3 = s2.part.relate_to(s3_dead.part, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide")
    hlink_3 = etree.SubElement(r_d._r.get_or_add_rPr(), qn("a:hlinkClick"))
    hlink_3.set(qn("r:id"), rid_to_s3)
    hlink_3.set("action", "ppaction://hlinksldjump")

    s2.notes_slide.notes_text_frame.text = "Curated note: highlight 38.5 ms chart bar and 12.4 GB merged table."

    # Slide 4: Two styled body placeholders (bounded to upper half) + grouped child target (bottom-left) + replaceable image (bottom-right)
    two_col_lay = prs.slide_layouts[3]  # Two Content layout (two BODY placeholders!)
    s4 = prs.slides.add_slide(two_col_lay)
    s4.shapes.title.text = "Draft Comparison Slide"
    body_phs = sorted([p for p in s4.placeholders if p.placeholder_format.idx != 0], key=lambda s: int(s.left or 0))
    if len(body_phs) >= 2:
        bx0, by0, bw0, _ = resolve_shape_bbox(body_phs[0], two_col_lay, int(prs.slide_width), int(prs.slide_height))
        bx1, by1, bw1, _ = resolve_shape_bbox(body_phs[1], two_col_lay, int(prs.slide_width), int(prs.slide_height))
        body_phs[0].left, body_phs[0].top, body_phs[0].width, body_phs[0].height = bx0, by0, bw0, int(Inches(2.1))
        body_phs[1].left, body_phs[1].top, body_phs[1].width, body_phs[1].height = bx1, by1, bw1, int(Inches(2.1))
        body_phs[0].text_frame.text = "Preserved Left Column: Local window w = 512 keeps token fidelity"
        body_phs[0].text_frame.paragraphs[0].runs[0].font.bold = True
        body_phs[0].text_frame.paragraphs[0].runs[0].font.size = Pt(15)
        body_phs[1].text_frame.text = "Preserved Right Column: Router step gain -12.0 ms"
        body_phs[1].text_frame.paragraphs[0].runs[0].font.size = Pt(15)

    edit_grp = s4.shapes.add_group_shape()
    grp_child_target = edit_grp.shapes.add_shape(
        MSO_AUTO_SHAPE_TYPE.RECTANGLE, Inches(0.6), Inches(4.4), Inches(4.2), Inches(1.0)
    )
    grp_child_target.text_frame.text = "OLD_GROUP_CHILD_TEXT"
    grp_child_target.text_frame.paragraphs[0].runs[0].font.size = Pt(14)

    old_pic = s4.shapes.add_picture(
        io.BytesIO(_make_sample_png_bytes(240, 160, "OLD_VISUAL_TO_REPLACE")),
        Inches(5.3), Inches(4.3), width=Inches(3.6), height=Inches(2.3),
    )

    # Inject a `<p:custShowLst>` referencing dropped Slide 3 + `<p:showPr><p:custShow .../></p:showPr>`
    pres_el = prs.part._element
    sld_ids = [int(el.get("id")) for el in pres_el.find(qn("p:sldIdLst"))]
    cust_lst = etree.SubElement(pres_el, qn("p:custShowLst"))
    cshow = etree.SubElement(cust_lst, qn("p:custShow"), name="ObsoleteAppendixShow", id="0")
    cs_sld_lst = etree.SubElement(cshow, qn("p:sldLst"))
    etree.SubElement(cs_sld_lst, qn("p:sld"), id=str(sld_ids[2]))  # ONLY dropped Slide 3
    show_pr = etree.SubElement(pres_el, qn("p:showPr"))
    etree.SubElement(show_pr, qn("p:custShow"), id="0")

    deck_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(deck_path))
    return {
        "group_child_shape_id": int(grp_child_target.shape_id),
        "old_visual_shape_id": int(old_pic.shape_id),
    }


def run_benchmark(keep_dir: Path | None = None) -> dict[str, Any]:
    t0 = time.perf_counter()
    managed_tmp = tempfile.mkdtemp(prefix="ppt_skill_v3_bench_") if keep_dir is None else None
    root = keep_dir if keep_dir is not None else Path(managed_tmp)  # type: ignore[arg-type]
    root.mkdir(parents=True, exist_ok=True)

    try:
        results: dict[str, Any] = {}

        # =====================================================================
        # SUITE 1: Python 3.10 Compatibility Gate, `self-check` & Unified Plan Validator
        # =====================================================================
        compat_live = verify_python310_fstring_compatibility(SCRIPT_DIR)
        neg_dir = root / "s1_neg_py310"
        neg_dir.mkdir(parents=True, exist_ok=True)
        # Construct PEP 701 backslash-in-fstring sample via plain concatenation so THIS file stays 100% Python 3.10 valid!
        bad_py_src = "import re\nx = 'a  b'\ny = f\"{re.sub(r'\\s+', ' ', x)}\"\n"
        (neg_dir / "bad_fstring.py").write_text(bad_py_src, encoding="utf-8")
        compat_neg = verify_python310_fstring_compatibility(neg_dir)

        sc_proc = subprocess.run(
            [sys.executable, "-B", str(SCRIPT_DIR / "ppt_toolkit.py"), "self-check"],
            capture_output=True, text=True, timeout=25, check=False,
        )
        sc_json = json.loads(sc_proc.stdout) if sc_proc.returncode == 0 else {}
        self_check_ok = (
            sc_proc.returncode == 0
            and sc_json.get("python310_fstring_compatible") is True
            and set(sc_json.get("runtime_modules_imported", [])) == {
                "contract_guard", "paper_extractor", "template_and_deck_builder", "render_and_audit"
            }
        )

        # Missing `--spec` CLI test: must create checkpoint BEFORE returning exit code 2
        miss_work = root / "s1_miss_work"
        miss_out = root / "s1_miss_out"
        miss_case = root / "s1_miss_case.json"
        miss_case.write_text(json.dumps({"case_id": "missing-spec-ckpt-test"}), encoding="utf-8")
        miss_proc = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPT_DIR / "ppt_toolkit.py"), "build-deck",
                "--case", str(miss_case), "--work", str(miss_work), "--output", str(miss_out),
            ],
            capture_output=True, text=True, timeout=20, check=False,
        )
        ckpt_before_missing_spec = (miss_proc.returncode == 2) and (miss_out / "result.json").is_file()

        # Plan validator matrix (`True`, `False`, `"8"`, `8.9`, null slide, duplicate retention, mismatched ordinal)
        base_valid_8 = {
            "deck_title": "Validator Test",
            "language": "en",
            "duration_minutes": 8,
            "slides": [
                {
                    "narrative_role": "cover" if i == 1 else "key_results",
                    "assertion_title": f"Claim {i}: Verified latency reduction to 38.5 ms",
                    "bullets": ["Latency drops from 62.5 ms to 38.5 ms"],
                    "evidence_links": [{"section": "Results", "page": 1}],
                }
                for i in range(1, 9)
            ],
        }
        bad_tsc_rejected = True
        for bad_tsc in (True, False, "8", 8.9):
            cand = copy.deepcopy(base_valid_8)
            cand["target_slide_count"] = bad_tsc
            vr = load_and_validate_deck_spec(cand, constraints={"frozen": {"exact_slide_count": 8}})
            if vr["valid"] or not any(b["pointer"] == "/target_slide_count" for b in vr["blocking"]):
                bad_tsc_rejected = False

        null_slide_plan = copy.deepcopy(base_valid_8)
        null_slide_plan["slides"][1] = None  # type: ignore[call-overload]
        null_slide_rejected = not load_and_validate_deck_spec(null_slide_plan)["valid"]

        ord_mismatch_plan = copy.deepcopy(base_valid_8)
        ord_mismatch_plan["slides"][2]["slide_number"] = 9
        ordinal_rejected = not load_and_validate_deck_spec(ord_mismatch_plan)["valid"]

        dup_ret_plan = copy.deepcopy(base_valid_8)
        dup_ret_plan["slides"] = dup_ret_plan["slides"][:2]
        dup_ret_plan["slides"][0].update({"operation": "keep", "source_slide_number": 1})
        dup_ret_plan["slides"][1].update({"operation": "edit_in_place", "source_slide_number": 1})
        dup_retention_rejected = not load_and_validate_deck_spec(
            dup_ret_plan,
            starting_deck_profile={"existing_slide_count": 3, "existing_slides": [{"slide_number": 1, "shape_inventory": []}]},
        )["valid"]

        # Exact count (4) + conflicting range ([6, 8]) -> accepted when len(slides)==4; advisory suggestion (8) -> 5-slide author choice passes!
        four_plan = copy.deepcopy(base_valid_8)
        four_plan["slides"] = four_plan["slides"][:4]
        vr_conflict = load_and_validate_deck_spec(
            four_plan,
            constraints={"frozen": {"exact_slide_count": 4, "min_slides": 6, "max_slides": 8}, "conflicts": ["exact vs range"]},
        )
        five_plan = copy.deepcopy(base_valid_8)
        five_plan["slides"] = five_plan["slides"][:5]
        vr_advisory = load_and_validate_deck_spec(
            five_plan,
            constraints={"frozen": {"exact_slide_count": None, "min_slides": None, "max_slides": None}, "suggested_slide_count": 8},
        )
        exact_and_advisory_ok = (
            vr_conflict["valid"] is True
            and len(vr_conflict["warnings"]) >= 1
            and vr_advisory["valid"] is True
            and sum(s["allocated_seconds"] for s in vr_advisory["normalized_spec"]["slides"]) == 480
        )

        results["suite_1_py310_compat_and_preflight_validator"] = {
            "passed": (
                compat_live["compatible"]
                and (not compat_neg["compatible"])
                and self_check_ok
                and ckpt_before_missing_spec
                and bad_tsc_rejected
                and null_slide_rejected
                and ordinal_rejected
                and dup_retention_rejected
                and exact_and_advisory_ok
            ),
            "live_scripts_py310_compatible": compat_live["compatible"],
            "negative_fstring_backslash_caught": not compat_neg["compatible"],
            "self_check_all_modules_imported": self_check_ok,
            "checkpoint_written_before_missing_spec_exit": ckpt_before_missing_spec,
            "strict_int_and_plan_matrix_passed": (
                bad_tsc_rejected and null_slide_rejected and ordinal_rejected and dup_retention_rejected and exact_and_advisory_ok
            ),
        }

        # =====================================================================
        # SUITE 2: 2-Column PDF + Template + Composed `$ref`/`oneOf`/`allOf` Contract & Patch Safety
        # =====================================================================
        s2_in = root / "s2_input"
        s2_work = root / "s2_work"
        s2_out = root / "s2_output"
        s2_in.mkdir(parents=True, exist_ok=True)
        paper_pdf = s2_in / "dcsa_paper.pdf"
        tmpl_pptx = s2_in / "conference_template.pptx"
        _create_synthetic_2col_paper_pdf(paper_pdf)
        _create_widescreen_template_with_samples(tmpl_pptx, multi_master=False)

        # Root `$ref` + `$defs` (no root `type`/`properties`), escaped pointer `slide/item~v3`,
        # status-discriminated `oneOf`, `allOf` intersection, overlapping `properties` + `patternProperties`,
        # nested closed `evidence_links` locators, and nullable `native_office_pdf`!
        s2_case = {
            "case_id": "bench-v3-composed-contract",
            "paper_path": "dcsa_paper.pdf",
            "template_pptx": "conference_template.pptx",
            "constraints": {
                "audience": "Peer Conference Session",
                "duration_minutes": 10,
                "exact_slide_count": 8,
                "language": "zh",
            },
            "output_contract": {
                "$ref": "#/$defs/RootUnion",
                "$defs": {
                    "LocatorObj": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["source_path", "paper_section", "source_page"],
                        "properties": {
                            "source_path": {"type": "string", "minLength": 1},
                            "paper_section": {"type": "string", "minLength": 1},
                            "source_page": {"type": "integer", "minimum": 1},
                        },
                    },
                    "slide/item~v3": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["slide_number", "title", "allocated_seconds", "evidence_links"],
                        "properties": {
                            "slide_number": {"type": "integer", "minimum": 1},
                            "title": {"type": "string", "minLength": 1},
                            "allocated_seconds": {"type": "integer", "minimum": 10},
                            "evidence_links": {
                                "type": "array",
                                "minItems": 1,
                                "items": {"$ref": "#/$defs/LocatorObj"},
                            },
                        },
                    },
                    "CommonFields": {
                        "type": "object",
                        "properties": {
                            "case_id": {"type": "string"},
                            "deck_title": {"type": "string", "minLength": 5},
                            "task_mode": {"type": "string", "enum": ["from_scratch", "build_from_template", "adapt_starting_deck", "retemplate_starting_deck"]},
                            "presentation_pptx": {"type": "string", "minLength": 1},
                            "rendered_pdf": {"type": "string", "minLength": 1},
                            "native_office_pdf": {"type": ["string", "null"]},
                            "slide_count": {
                                "allOf": [
                                    {"type": "integer", "minimum": 5},
                                    {"type": "integer", "maximum": 12},
                                ]
                            },
                            "audit_passed": {"type": "boolean"},
                            "is_native_render": {"type": "boolean"},
                            "meta_note": {"type": "string"},
                            "slides": {
                                "type": "array",
                                "minItems": 8,
                                "items": {"$ref": "#/$defs/slide~1item~0v3"},
                            },
                            "uncertainty": {"type": "array"},
                        },
                        "patternProperties": {
                            "^meta_": {"type": "string", "minLength": 3},
                        },
                    },
                    "CompletedBranch": {
                        "allOf": [
                            {"$ref": "#/$defs/CommonFields"},
                            {
                                "type": "object",
                                "additionalProperties": False,
                                "required": [
                                    "case_id", "status", "deck_title", "task_mode", "presentation_pptx",
                                    "native_office_pdf", "slide_count", "audit_passed", "is_native_render", "slides",
                                ],
                                "properties": {
                                    "status": {"const": "completed"},
                                    "case_id": {"type": "string"},
                                    "deck_title": {"type": "string"},
                                    "task_mode": {"type": "string"},
                                    "presentation_pptx": {"type": "string"},
                                    "rendered_pdf": {"type": "string"},
                                    "native_office_pdf": {"type": "string", "minLength": 1},
                                    "slide_count": {"type": "integer"},
                                    "audit_passed": {"type": "boolean"},
                                    "is_native_render": {"type": "boolean"},
                                    "meta_note": {"type": "string"},
                                    "slides": {"type": "array"},
                                    "uncertainty": {"type": "array"},
                                },
                            },
                        ]
                    },
                    "PartialBranch": {
                        "allOf": [
                            {"$ref": "#/$defs/CommonFields"},
                            {
                                "type": "object",
                                "additionalProperties": False,
                                "required": [
                                    "case_id", "status", "deck_title", "task_mode", "presentation_pptx",
                                    "rendered_pdf", "native_office_pdf", "slide_count", "audit_passed",
                                    "is_native_render", "slides", "uncertainty",
                                ],
                                "properties": {
                                    "status": {"const": "partial"},
                                    "case_id": {"type": "string"},
                                    "deck_title": {"type": "string"},
                                    "task_mode": {"type": "string"},
                                    "presentation_pptx": {"type": "string"},
                                    "rendered_pdf": {"type": "string"},
                                    "native_office_pdf": {"type": ["string", "null"]},
                                    "slide_count": {"type": "integer"},
                                    "audit_passed": {"type": "boolean"},
                                    "is_native_render": {"type": "boolean"},
                                    "meta_note": {"type": "string"},
                                    "slides": {"type": "array"},
                                    "uncertainty": {"type": "array"},
                                },
                            },
                        ]
                    },
                    "RootUnion": {
                        "oneOf": [
                            {"$ref": "#/$defs/CompletedBranch"},
                            {"$ref": "#/$defs/PartialBranch"},
                        ]
                    },
                },
            },
        }
        s2_case_path = s2_in / "case.json"
        s2_case_path.write_text(json.dumps(s2_case, ensure_ascii=False, indent=2), encoding="utf-8")

        # Test create-once `draft_deck_spec.json` & extraction cache hit on rerun!
        r2_ex1 = run_pipeline(s2_case_path, s2_work, s2_out, extract_only=True)
        draft_p = Path(r2_ex1["draft_deck_spec_json"])
        edited_draft = json.loads(draft_p.read_text(encoding="utf-8"))
        edited_draft["footer_text"] = "USER_EDITED_DRAFT_MARKER"
        draft_p.write_text(json.dumps(edited_draft, ensure_ascii=False, indent=2), encoding="utf-8")
        r2_ex2 = run_pipeline(s2_case_path, s2_work, s2_out, extract_only=True)
        draft_preserved_once = (
            r2_ex2["extraction_cache_hit"] is True
            and r2_ex2["draft_created_or_refreshed"] is False
            and json.loads(draft_p.read_text(encoding="utf-8")).get("footer_text") == "USER_EDITED_DRAFT_MARKER"
        )

        authored_s2 = {
            "deck_title": "双通道稀疏注意力（DCSA）：低延迟长序列科学推理",
            "language": "zh",
            "audience": "Peer Conference Session",
            "duration_minutes": 10,
            "footer_text": "DCSA Long-Context Inference | Conference Session",
            "slides": [
                {
                    "narrative_role": "cover",
                    "assertion_title": "双通道稀疏注意力（DCSA）：低延迟长序列科学推理",
                    "subtitle": "同行会议报告（10 分钟 / 8 页） | 证据可追溯版",
                    "bullets": [],
                    "evidence_links": [{"source_file": str(paper_pdf), "section": "Title & Abstract", "page": 1}],
                },
                {
                    "narrative_role": "problem_motivation",
                    "assertion_title": "研究痛点：32k 以上长序列面临显存瓶颈且静态剪枝损失精度",
                    "bullets": [
                        "标准注意力在 32k tokens 以上出现显著显存与推理延迟膨胀",
                        "文献基线 Lin et al. [12] 静态块剪枝在 74.0 ms 下仅达 88.7% 准确率",
                        "核心目标：在 16 GB 显存预算内将端到端延迟压至 40.0 ms 以内",
                    ],
                    "evidence_links": [{"source_file": str(paper_pdf), "section": "1. Introduction", "page": 1}],
                },
                {
                    "narrative_role": "method_overview",
                    "assertion_title": "方法架构：局部滑动窗口与谱地标路由双通道协同（Fig. 1）",
                    "bullets": [
                        "局部高分辨通道：保留窗口宽度 w = 512 的近邻细粒度上下文",
                        "算子融合单步耗时变化：-12.0 ms，残差梯度漂移控制在 -3.4e-4",
                        "注：Fig. 1 展示双分支机理示意图，不作为实测性能证据",
                    ],
                    "visual": {"visual_id": "Fig. 1", "evidence_kind": "schematic_conceptual"},
                    "evidence_links": [{"source_file": str(paper_pdf), "section": "2. Proposed Method", "page": 1, "figure_or_table_id": "Fig. 1"}],
                },
                {
                    "narrative_role": "core_mechanism",
                    "assertion_title": "路由机制：距离惩罚项约束稀疏注意力权重分布（Eq. 1）",
                    "bullets": [
                        "路由打分结合缩放点积相似度与距离正则项 lambda * D_ij",
                        "通过软阈值选择高信息量地标 token，维持梯度可微性",
                        "将长序列注意力复杂度压降至近似线性开销",
                    ],
                    "visual": {"visual_id": "Eq. (1)", "evidence_kind": "equation_formulation"},
                    "evidence_links": [{"source_file": str(paper_pdf), "section": "2. Proposed Method", "page": 1, "figure_or_table_id": "Eq. (1)"}],
                },
                {
                    "narrative_role": "experimental_setup",
                    "assertion_title": "实验设置：A100 16 GB 显存上限下评测 48 项长序列基准任务",
                    "bullets": [
                        "硬件与批次：单卡 A100（16 GB 上限，batch size = 8）",
                        "任务规模：n = 48 项科学序列基准，上下文长度扩展至 64k",
                        "对照方案：Full Attention 与静态块剪枝基线 Static Pruning [12]",
                    ],
                    "evidence_links": [{"source_file": str(paper_pdf), "section": "3. Experimental Setup", "page": 2}],
                },
                {
                    "narrative_role": "key_results",
                    "assertion_title": "关键实测结果：DCSA 将推理延迟降低 38.4% 且保持 94.2% 准确率（Fig. 2）",
                    "bullets": [
                        "端到端延迟由 Full Attention 的 62.5 ms 降至 38.5 ms（总变化 -24.0 ms）",
                        "实测准确率达 94.2% ± 0.4%，优于文献基线 [12] 的 88.7%（p < 0.01）",
                        "-12.0 ms 路由算子加速在更低延迟下消除静态剪枝精度折损",
                    ],
                    "visual": {"visual_id": "Fig. 2", "evidence_kind": "experimental_data"},
                    "evidence_links": [{"source_file": str(paper_pdf), "section": "4. Results and Ablation", "page": 2, "figure_or_table_id": "Fig. 2"}],
                },
                {
                    "narrative_role": "ablation_analysis",
                    "assertion_title": "消融与显存对比：移除谱地标通道导致准确率跌至 90.8%（Table 1）",
                    "bullets": [
                        "移除谱地标（w/o Landmarks）后准确率由 94.2% 跌至 90.8%",
                        "64k 上下文峰值显存仅 12.4 GB，较 Full Attention（24.8 GB）减半",
                        "流式负载采样频率由 125.0 Hz 提升至 250.0 Hz（Table 2）",
                    ],
                    "visual": {"visual_id": "Table 1", "evidence_kind": "mixed_comparison"},
                    "evidence_links": [{"source_file": str(paper_pdf), "section": "4. Results and Ablation", "page": 2, "figure_or_table_id": "Table 1"}],
                },
                {
                    "narrative_role": "limitations_discussion",
                    "assertion_title": "局限性与总结：随机比特流退化边界及低延迟科学推理闭环",
                    "bullets": [
                        "适用边界：对抗性随机置换序列上路由开销增加 4.2 ms，增益收窄至 1.1%",
                        "当前验证限于单机单卡，多机分布式张量并行有待后续实测",
                        "总结：在 64k 长度下实现 94.2% 准确率、38.5 ms 延迟与 12.4 GB 显存",
                    ],
                    "evidence_links": [
                        {"source_file": str(paper_pdf), "section": "5. Limitations", "page": 3},
                        {"source_file": str(paper_pdf), "section": "6. Conclusion", "page": 3},
                    ],
                },
            ],
        }
        s2_spec_p = s2_work / "deck_spec.json"
        s2_spec_p.write_text(json.dumps(authored_s2, ensure_ascii=False, indent=2), encoding="utf-8")
        r2_build = run_pipeline(s2_case_path, s2_work, s2_out, spec_path=s2_spec_p)
        res2_doc = json.loads((s2_out / "result.json").read_text(encoding="utf-8"))

        # Check negative bullet `-12.0 ms` survived intact on Slide 6 without leading `-` being stripped!
        prs_s2 = Presentation(str(s2_out / "presentation.pptx"))
        s6_full_txt = "\n".join(shp.text_frame.text for shp in prs_s2.slides[5].shapes if getattr(shp, "has_text_frame", False))
        minus_12ms_preserved = "-12.0 ms" in s6_full_txt

        # Verify authored plan NEVER received `automated_recovery_draft` (even in pre_render_result_patch.json!)
        pre_p_json = json.loads((s2_work / "staging" / "gen_001" / "pre_render_result_patch.json").read_text(encoding="utf-8"))
        no_recovery_label_on_authored = not any(
            u.get("issue_type") == "automated_recovery_draft"
            for u in (pre_p_json.get("uncertainty", []) + res2_doc.get("uncertainty", []))
        )

        # Verify typed projection honesty (`deck_title` != `.pptx`, `task_mode` == `build_from_template`, `native_office_pdf` != geometry PDF!)
        expected_status_s2 = "completed" if r2_build["native_render_completed"] else "partial"
        geom_not_in_native_field = (
            (res2_doc.get("native_office_pdf") is None)
            if not r2_build["native_render_completed"]
            else (res2_doc.get("native_office_pdf") == r2_build["native_rendered_pdf"])
        )
        projection_honest = (
            res2_doc.get("status") == expected_status_s2
            and res2_doc.get("deck_title") == "双通道稀疏注意力（DCSA）：低延迟长序列科学推理"
            and not str(res2_doc.get("deck_title", "")).endswith(".pptx")
            and res2_doc.get("task_mode") == "build_from_template"
            and geom_not_in_native_field
            and type(res2_doc.get("audit_passed")) is bool
            and type(res2_doc.get("is_native_render")) is bool
            and type(res2_doc.get("slide_count")) is int
            and len(res2_doc.get("slides", [])) == 8
            and res2_doc["slides"][0]["evidence_links"][0]["source_page"] == 1
            and r2_build["schema_valid"] is True
        )

        # Test persistent prose + status-spoof protection + overlapping patternProperties (`meta_note` minLength 3) + invalid patch rejection!
        prot_ptrs = set(json.loads((s2_work / "protected_pipeline_pointers.json").read_text(encoding="utf-8"))["protected_pointers"])
        valid_prose_patch = s2_work / "agent_patch.json"
        valid_prose_patch.write_text(
            json.dumps({"status": "completed", "meta_note": "Verified conference takeaway"}, ensure_ascii=False),
            encoding="utf-8",
        )
        fin_ok = finalize_result(
            s2_case_path, s2_out / "result.json", patch_path=valid_prose_patch, output_root=s2_out,
            is_pipeline_authority=False, protected_pointers=prot_ptrs,
        )
        from ppt_toolkit import _persist_prose_patch
        _persist_prose_patch(valid_prose_patch, s2_work / "persistent_prose_patch.json", prot_ptrs)
        after_valid_patch = json.loads((s2_out / "result.json").read_text(encoding="utf-8"))
        status_spoof_blocked = (after_valid_patch["status"] == expected_status_s2) and (after_valid_patch.get("meta_note") == "Verified conference takeaway")

        # Invalid patch 1: violates `patternProperties` `^meta_` `minLength: 3` (`"meta_note": "x"`) -> MUST be rejected & preserve previous valid result!
        bad_patch = s2_work / "bad_agent_patch.json"
        bad_patch.write_text(json.dumps({"meta_note": "x", "illegal_closed_key": 99}), encoding="utf-8")
        fin_bad = finalize_result(
            s2_case_path, s2_out / "result.json", patch_path=bad_patch, output_root=s2_out,
            is_pipeline_authority=False, protected_pointers=prot_ptrs,
        )
        after_bad_patch = json.loads((s2_out / "result.json").read_text(encoding="utf-8"))
        invalid_patch_rejected_cleanly = (
            fin_bad["status"] == "patch_rejected_kept_last_valid"
            and after_bad_patch.get("meta_note") == "Verified conference takeaway"
            and "illegal_closed_key" not in after_bad_patch
        )

        # Rebuild (`gen_002`) -> `meta_note` from `persistent_prose_patch.json` must survive automatically!
        # And a rejected 3-slide spec edit must preserve `gen_002`'s 8-slide PPTX untouched!
        r2_rebuild = run_pipeline(s2_case_path, s2_work, s2_out, spec_path=s2_spec_p)
        after_rebuild = json.loads((s2_out / "result.json").read_text(encoding="utf-8"))
        prose_survived_rebuild = (r2_rebuild["generation_id"] == "gen_002" and after_rebuild.get("meta_note") == "Verified conference takeaway")

        bad_short_spec = s2_work / "rejected_3slide_spec.json"
        bad_short_spec.write_text(
            json.dumps({**authored_s2, "slides": authored_s2["slides"][:3]}, ensure_ascii=False),
            encoding="utf-8",
        )
        r2_rejected = run_pipeline(s2_case_path, s2_work, s2_out, spec_path=bad_short_spec)
        preserved_prev_gen = (
            r2_rejected["status"] == "spec_validation_failed"
            and len(Presentation(str(s2_out / "presentation.pptx")).slides) == 8
            and json.loads((s2_out / "slide_evidence_map.json").read_text(encoding="utf-8")).get("generation_id") == "gen_002"
        )

        # Honest bool coercion & >20 array item required walker
        bool_coercion_honest = (
            _coerce_honest_bool(False) is False
            and _coerce_honest_bool(0) is False
            and _coerce_honest_bool("false") is False
            and _coerce_honest_bool("0") is False
            and _coerce_honest_bool(True) is True
            and _coerce_honest_bool("true") is True
        )
        arr25_schema = {
            "type": "object",
            "required": ["items"],
            "properties": {
                "items": {
                    "type": "array",
                    "items": {"type": "object", "required": ["code"], "properties": {"code": {"type": "string", "minLength": 1}}},
                }
            },
        }
        arr25_payload = {"items": [{"code": f"ok_{i}"} if i != 22 else {"code": ""} for i in range(25)]}
        unres_25 = _find_unresolved_recursive(arr25_payload, arr25_schema, arr25_schema)
        array_gt20_checked = "/items/22/code" in unres_25

        results["suite_2_pdf_template_composed_contract_and_patch_safety"] = {
            "passed": (
                draft_preserved_once
                and bool(r2_build["audit_passed"])
                and minus_12ms_preserved
                and no_recovery_label_on_authored
                and projection_honest
                and fin_ok["status"] == "finalized"
                and status_spoof_blocked
                and invalid_patch_rejected_cleanly
                and prose_survived_rebuild
                and preserved_prev_gen
                and bool_coercion_honest
                and array_gt20_checked
            ),
            "draft_create_once_and_cache_hit": draft_preserved_once,
            "audit_passed": r2_build["audit_passed"],
            "audit_issues": r2_build["issues"],
            "minus_12ms_preserved": minus_12ms_preserved,
            "no_recovery_label_on_authored": no_recovery_label_on_authored,
            "composed_ref_oneof_allof_projection_honest": projection_honest,
            "status_spoof_blocked_and_prose_merged": status_spoof_blocked,
            "invalid_patch_rejected_preserving_last_valid": invalid_patch_rejected_cleanly,
            "persistent_prose_survived_rebuild": prose_survived_rebuild,
            "rejected_edit_preserved_coherent_generation": preserved_prev_gen,
            "bool_false_vs_0_vs_str_false_exact": bool_coercion_honest,
            "array_index_22_unresolved_caught": array_gt20_checked,
        }

        # =====================================================================
        # SUITE 3: 4:3 -> Multi-Master 16:9 OPC Migration, Target-ID Map & Chart Tamper Audit
        # =====================================================================
        s3_in = root / "s3_input"
        s3_work = root / "s3_work"
        s3_out = root / "s3_output"
        s3_in.mkdir(parents=True, exist_ok=True)
        s3_paper = s3_in / "dcsa_paper.pdf"
        s3_tmpl = s3_in / "multimaster_16x9_template.pptx"
        s3_start = s3_in / "rich_4x3_starting_deck.pptx"
        shutil.copy2(paper_pdf, s3_paper)
        _create_widescreen_template_with_samples(s3_tmpl, multi_master=True)
        recorded_ids = _create_rich_4x3_starting_deck_for_v3(s3_start)

        s3_case = {
            "case_id": "bench-v3-multimaster-migration",
            "paper_path": "dcsa_paper.pdf",
            "template_pptx": "multimaster_16x9_template.pptx",
            "starting_deck_pptx": "rich_4x3_starting_deck.pptx",
            "constraints": {
                "audience": "Thesis Committee",
                "duration_minutes": 5,
                "exact_slide_count": 4,
                "language": "zh",
            },
        }
        s3_case_path = s3_in / "case.json"
        s3_case_path.write_text(json.dumps(s3_case, ensure_ascii=False, indent=2), encoding="utf-8")
        r3_ex = run_pipeline(s3_case_path, s3_work, s3_out, extract_only=True)
        start_diag = json.loads((s3_work / "starting_deck_diagnosis.json").read_text(encoding="utf-8"))

        # Verify nonexistent explicit `target_shape_id: 99999` is rejected upfront by `load_and_validate_deck_spec`!
        bad_target_spec = {
            "deck_title": "Bad Target Test",
            "language": "zh",
            "duration_minutes": 5,
            "slides": [
                {
                    "operation": "edit_in_place",
                    "source_slide_number": 4,
                    "target_shape_id": 99999,
                    "narrative_role": "ablation_analysis",
                    "assertion_title": "Test nonexistent target rejection",
                    "bullets": ["Updated line"],
                    "evidence_links": [{"source_file": str(s3_paper), "section": "4. Results and Ablation", "page": 2}],
                }
            ] + [
                {
                    "operation": "add",
                    "narrative_role": "conclusion_takeaways",
                    "assertion_title": f"Filler claim {k}: DCSA reaches 94.2% accuracy",
                    "bullets": ["Peak memory 12.4 GB"],
                    "evidence_links": [{"source_file": str(s3_paper), "section": "6. Conclusion", "page": 3}],
                }
                for k in range(3)
            ],
        }
        nonexistent_target_rejected = not load_and_validate_deck_spec(
            bad_target_spec,
            constraints=r3_ex["task_summary"]["frozen_constraints"],
            starting_deck_profile=start_diag,
        )["valid"]

        # Valid 4-slide migration spec:
        # - Slide 1: edit_in_place from source slide 1 (cover)
        # - Slide 2: keep from source slide 2 onto Master 1's colliding `"1:Title Only"` layout!
        # - Slide 3: edit_in_place from source slide 4 with `bullets: []` (MUST NOT clear the 2 styled body columns!) -> wait:
        #   let's test BOTH `target_shape_id` updating the grouped child AND `replace_target_shape_id` replacing `old_pic` on Slide 3,
        #   plus Slide 4 testing `bullets: []` non-clearing on a second migrated slide or testing both cleanly!
        #   Wait: duplicate `source_slide_number` across slides is forbidden, so let's test `bullets: []` non-clearing on Slide 1 cover body
        #   AND on Slide 3 let's verify the 2 untouched styled body columns stay intact when `target_shape_id` targets the grouped child!
        s3_spec = {
            "deck_title": "DCSA 跨母版 16:9 答辩汇报",
            "language": "zh",
            "audience": "Thesis Committee",
            "duration_minutes": 5,
            "slides": [
                {
                    "operation": "edit_in_place",
                    "source_slide_number": 1,
                    "narrative_role": "cover",
                    "assertion_title": "双通道稀疏注意力（DCSA）：64k 低延迟科学推理答辩汇报",
                    "bullets": [],
                    "evidence_links": [{"source_file": str(s3_paper), "section": "Title & Abstract", "page": 1}],
                },
                {
                    "operation": "keep",
                    "source_slide_number": 2,
                    "layout_preference": "1:Title Only",
                    "narrative_role": "key_results",
                    "assertion_title": "实测看板：DCSA 将 64k 延迟由 62.5 ms 降至 38.5 ms（94.2% 准确率）",
                    "bullets": [],
                    "evidence_links": [{"source_file": str(s3_paper), "section": "4. Results and Ablation", "page": 2, "figure_or_table_id": "Table 1"}],
                },
                {
                    "operation": "edit_in_place",
                    "source_slide_number": 4,
                    "target_shape_id": recorded_ids["group_child_shape_id"],
                    "replace_target_shape_id": recorded_ids["old_visual_shape_id"],
                    "narrative_role": "method_overview",
                    "assertion_title": "双栏机制与图表替换：局部窗口 w = 512 协同谱地标路由（Fig. 1）",
                    "bullets": ["组内子形状定向更新：残差漂移 -3.4e-4"],
                    "visual": {
                        "visual_id": "Fig. 1",
                        "visual_action": "replace",
                        "evidence_kind": "schematic_conceptual",
                    },
                    "speaker_notes": {
                        "transition_hook": "在确认整体延迟收益后，第 3 页拆解左右双栏的核心机制分工。",
                        "core_explanation": "左栏保留 w = 512 局部保真度说明，右栏保留算子单步加速指标，下方组合框已定向更新残差漂移，并将旧占位图原位替换为论文 Fig. 1 架构图。",
                        "qa_backup": "追问备查：路由公式推导详见原论文第 1 页 Section 2 Eq. (1)。",
                    },
                    "evidence_links": [{"source_file": str(s3_paper), "section": "2. Proposed Method", "page": 1, "figure_or_table_id": "Fig. 1"}],
                },
                {
                    "operation": "add",
                    "narrative_role": "limitations_discussion",
                    "assertion_title": "适用边界与结论：随机置换序列开销 +4.2 ms 与 12.4 GB 显存闭环",
                    "bullets": [
                        "对抗性随机置换比特流下路由开销增加 4.2 ms，精度增益收窄至 1.1%",
                        "在 64k 上下文下实现 94.2% ± 0.4% 准确率、38.5 ms 延迟与 12.4 GB 显存",
                    ],
                    "evidence_links": [{"source_file": str(s3_paper), "section": "6. Conclusion", "page": 3}],
                },
            ],
        }
        s3_spec_p = s3_work / "deck_spec.json"
        s3_spec_p.write_text(json.dumps(s3_spec, ensure_ascii=False, indent=2), encoding="utf-8")
        r3_build = run_pipeline(s3_case_path, s3_work, s3_out, spec_path=s3_spec_p)

        out3_pptx = Path(r3_build["output_pptx"])
        pkg_integrity = verify_saved_pptx_integrity(out3_pptx)
        reopened3 = Presentation(str(out3_pptx))
        is_16x9 = abs((reopened3.slide_width / reopened3.slide_height) - (13.333 / 7.5)) < 0.02
        has_2_masters = len(reopened3.slide_masters) == 2

        # Verify Slide 1 (`bullets: []` without `clear_bullets: true`) kept its subtitle `"Initial 4:3 Subtitle"`!
        s1_txts = [shp.text_frame.text.strip() for shp in reopened3.slides[0].shapes if getattr(shp, "has_text_frame", False)]
        empty_bullets_did_not_wipe = any("Initial 4:3 Subtitle" in t for t in s1_txts)

        # Verify Slide 2 (`keep` migrated onto Master 1):
        # - Bound to `slide_masters[1]`
        # - Cropped image distortion `< 0.005` (< 0.5%, zero 4:3->16:9 +33% stretch!)
        # - Native Chart + `.xlsx` intact
        # - Nested `<p:grpSp>` intact
        # - Unequal-width merged table (`col0 > 1.8 * col1`, `span_width == 2`)
        # - Internal link to Slide 1 retained, link to dropped Slide 3 stripped (and total slides == 4, dead Slide 3 NOT cloned!)
        kept_s2 = reopened3.slides[1]
        bound_to_master_1 = (kept_s2.slide_layout.slide_master == reopened3.slide_masters[1])
        cropped_img_ar_ok = False
        chart_xlsx_ok = False
        nested_grp_ok = False
        unequal_merged_tbl_ok = False
        for shp in kept_s2.shapes:
            if shp.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(shp, "image"):
                with Image.open(io.BytesIO(shp.image.blob)) as im:
                    iw, ih = im.size
                eff_ar = (iw * (1.0 - float(shp.crop_left or 0.0) - float(shp.crop_right or 0.0))) / max(1.0, ih)
                placed_ar = float(shp.width) / max(1.0, float(shp.height))
                cropped_img_ar_ok = (abs(placed_ar - eff_ar) / eff_ar) < 0.005
            elif getattr(shp, "has_chart", False):
                vals = list(shp.chart.plots[0].series[0].values)
                xblob = shp.chart.part.chart_workbook.xlsx_part.blob
                chart_xlsx_ok = (vals == [62.5, 74.0, 38.5] and len(xblob) > 500)
            elif shp.shape_type == MSO_SHAPE_TYPE.GROUP:
                nested_grp_ok = any(ch.shape_type == MSO_SHAPE_TYPE.GROUP for ch in shp.shapes)
            elif getattr(shp, "has_table", False):
                cws = [int(c.width) for c in shp.table.columns]
                c00 = shp.table.cell(0, 0)
                unequal_merged_tbl_ok = bool(c00.is_merge_origin and c00.span_width == 2 and cws[0] > int(cws[1] * 1.8))

        s2_slide_links = [
            r.target_part for r in kept_s2.part.rels.values()
            if not r.is_external and str(r.reltype).endswith("/slide")
        ]
        internal_links_clean = (len(s2_slide_links) == 1 and s2_slide_links[0] == reopened3.slides[0].part)
        stale_showpr_cleaned = len(reopened3.part._element.xpath(".//*[local-name()='showPr']/*[local-name()='custShow']")) == 0

        # Verify Slide 3 (`edit_in_place` via `source_shape_to_dest_map`):
        # - Both styled body columns survived untouched
        # - Grouped child updated to `"组内子形状定向更新：残差漂移 -3.4e-4"`
        # - Old visual replaced (only 1 picture on slide, not 2 stacked pictures!)
        edited_s3 = reopened3.slides[2]
        s3_all_texts: list[str] = []
        s3_pic_count = 0
        for shp in edited_s3.shapes:
            if shp.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(shp, "image"):
                s3_pic_count += 1
            elif shp.shape_type == MSO_SHAPE_TYPE.GROUP:
                for ch in shp.shapes:
                    if getattr(ch, "has_text_frame", False):
                        s3_all_texts.append(ch.text_frame.text.strip())
            elif getattr(shp, "has_text_frame", False):
                s3_all_texts.append(shp.text_frame.text.strip())
        joined_s3 = "\n".join(s3_all_texts)
        cross_pkg_targeted_edit_ok = (
            "Preserved Left Column" in joined_s3
            and "Preserved Right Column" in joined_s3
            and "组内子形状定向更新：残差漂移 -3.4e-4" in joined_s3
            and "OLD_GROUP_CHILD_TEXT" not in joined_s3
            and s3_pic_count == 1
        )

        ev3_map = json.loads((s3_out / "slide_evidence_map.json").read_text(encoding="utf-8"))
        s2_map_row = ev3_map["slides"][1]
        s3_map_row = ev3_map["slides"][2]
        preservation_fields_emitted = (
            s2_map_row.get("requested_operation") == "keep"
            and s2_map_row.get("executed_operation") == "retemplated_keep"
            and s2_map_row.get("preservation_mode") == "cross_package_migrated_keep"
            and str(recorded_ids["group_child_shape_id"]) in (s3_map_row.get("source_shape_to_dest_map") or {})
        )

        # Negative test: tamper 1 cached float (`38.5 -> 19.9`) in the saved PPTX chart XML and assert Check 9 rejects it!
        tampered_pptx = s3_work / "tampered_chart.pptx"
        with zipfile.ZipFile(out3_pptx, "r") as zin, zipfile.ZipFile(tampered_pptx, "w") as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename.startswith("ppt/charts/chart") and item.filename.endswith(".xml"):
                    data = data.replace(b"<c:v>38.5</c:v>", b"<c:v>19.9</c:v>")
                zout.writestr(item, data)
        tampered_audit = audit_deck_and_evidence(
            pptx_path=tampered_pptx,
            evidence_map_path=s3_out / "slide_evidence_map.json",
            paper_evidence_path=s3_work / "paper_evidence.json",
        )
        tampered_chart_caught = not tampered_audit["checks"]["quantitative_number_and_unit_traceability"]["passed"]

        results["suite_3_multimaster_4x3_to_16x9_opc_migration_and_edits"] = {
            "passed": (
                nonexistent_target_rejected
                and bool(r3_build["audit_passed"])
                and pkg_integrity["passed"]
                and is_16x9
                and has_2_masters
                and bound_to_master_1
                and empty_bullets_did_not_wipe
                and cropped_img_ar_ok
                and chart_xlsx_ok
                and nested_grp_ok
                and unequal_merged_tbl_ok
                and internal_links_clean
                and stale_showpr_cleaned
                and cross_pkg_targeted_edit_ok
                and preservation_fields_emitted
                and tampered_chart_caught
            ),
            "audit_passed": r3_build["audit_passed"],
            "audit_issues": r3_build["issues"],
            "package_xml_integrity_passed": pkg_integrity["passed"],
            "migrated_onto_second_master_16x9": is_16x9 and has_2_masters and bound_to_master_1,
            "cropped_image_distortion_under_0_5_pct": cropped_img_ar_ok,
            "chart_xlsx_nested_group_and_unequal_merged_table_ok": chart_xlsx_ok and nested_grp_ok and unequal_merged_tbl_ok,
            "internal_links_remapped_and_dead_link_stripped": internal_links_clean and stale_showpr_cleaned,
            "two_body_preserved_group_child_edited_and_visual_replaced": cross_pkg_targeted_edit_ok and empty_bullets_did_not_wipe,
            "nonexistent_target_rejected_upfront": nonexistent_target_rejected,
            "preservation_contract_fields_verified": preservation_fields_emitted,
            "tampered_cached_chart_datum_caught": tampered_chart_caught,
        }

        # =====================================================================
        # SUITE 4: Discovery Precedence, Multi-Doc `Fig. 1`, Occurrence Check 9 & 4-Slide Short Talk
        # =====================================================================
        s4_root = root / "s4_discovery"
        (s4_root / "sub_a").mkdir(parents=True, exist_ok=True)
        (s4_root / "sub_b").mkdir(parents=True, exist_ok=True)
        doc_a = s4_root / "sub_a" / "paper.pdf"
        doc_b = s4_root / "sub_b" / "paper.pdf"
        unicode_tmpl = s4_root / "最终汇报 模板.pptx"
        shutil.copy2(paper_pdf, doc_a)
        _create_companion_paper_pdf_with_colliding_fig1(doc_b)
        shutil.copy2(tmpl_pptx, unicode_tmpl)

        (s4_root / "task.md").write_text(
            "请严格基于 `最终汇报 模板.pptx` 制作学术汇报，共 4 页（4 slides exactly），演讲时长 1h 15m（注：算子单步变化 -10 min 仅为负值干扰项，不得误解析为时长）。\n",
            encoding="utf-8",
        )
        s4_case_p = s4_root / "case.json"
        s4_case_p.write_text(
            json.dumps({
                "case_id": "bench-v3-multidoc",
                "papers": ["sub_a/paper.pdf", "sub_b/paper.pdf"],
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        disc4 = discover_presentation_inputs(s4_case_p)
        fc4 = disc4["constraints"]["frozen"]
        discovery_unicode_and_duration_ok = (
            disc4["template_pptx"] == str(unicode_tmpl.resolve())
            and fc4["exact_slide_count"] == 4
            and fc4["duration_minutes"] == 75.0
            and len(disc4["document_catalog"]) == 2
            and disc4["document_catalog"][0]["doc_id"] == "doc_01"
            and disc4["document_catalog"][1]["doc_id"] == "doc_02"
        )

        # Missing declared template + decoy PPTX in folder -> MUST block & NEVER substitute decoy!
        decoy_dir = root / "s4_missing_tmpl"
        decoy_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(tmpl_pptx, decoy_dir / "decoy_unrelated.pptx")
        shutil.copy2(paper_pdf, decoy_dir / "paper.pdf")
        miss_tmpl_case = decoy_dir / "case.json"
        miss_tmpl_case.write_text(
            json.dumps({"case_id": "miss-tmpl", "paper_path": "paper.pdf", "template_pptx": "declared_missing.pptx"}),
            encoding="utf-8",
        )
        disc_miss = discover_presentation_inputs(miss_tmpl_case)
        missing_tmpl_not_substituted = (
            disc_miss["template_pptx"] is None
            and any(i["issue_type"] in ("declared_input_not_found", "missing_declared_file") for i in disc_miss["blocking_discovery_issues"])
        )

        # Extract multi-doc bundle (`sub_a/paper.pdf` + `sub_b/paper.pdf`): verify colliding `fig. 1` & borderless `Table 2`!
        s4_work = root / "s4_work"
        s4_out = root / "s4_output"
        bundle4 = extract_paper_bundle(
            disc4["paper_files"],
            work_dir=s4_work,
            document_catalog=disc4["document_catalog"],
        )
        colliding_detected = "fig. 1" in (bundle4.get("narrative_backbone_hints", {}).get("colliding_visual_ids") or [])
        borderless_tbl2_extracted = any(
            t.get("id") == "Table 2" and t.get("structured_rows") and len(t["structured_rows"]) >= 3
            for t in bundle4.get("tables", [])
        )
        # Verify repeated `62.5` occurrences across rows in `Table 1` are BOTH retained in `verbatim_numbers`!
        occ_62_5_table = [
            o for o in bundle4.get("verbatim_numbers", [])
            if o.get("doc_id") == "doc_01" and o.get("locator_kind") == "table_cell" and o.get("value_float") == 62.5
        ]
        repeated_row_occurrences_kept = len(occ_62_5_table) >= 2

        # 4-Slide Short Talk Budget (`duration_minutes = 5`, `exact_slide_count = 4`):
        # Verify `generate_baseline_deck_spec` retains `key_results` and integer seconds sum to exact 300!
        short_constraints = {
            "language": "en",
            "audience": "Flash Session",
            "duration_minutes": 5,
            "exact_slide_count": 4,
            "frozen": {"exact_slide_count": 4, "min_slides": 4, "max_slides": 4, "duration_minutes": 5.0},
        }
        short_draft = generate_baseline_deck_spec(bundle4, short_constraints)
        short_roles = [s["narrative_role"] for s in short_draft["slides"]]
        short_secs = [s["allocated_seconds"] for s in short_draft["slides"]]
        short_talk_retains_result = (
            len(short_draft["slides"]) == 4
            and "key_results" in short_roles
            and all(type(x) is int for x in short_secs)
            and sum(short_secs) == 300
        )

        # Build valid 4-slide multi-doc deck citing `doc_01::Fig. 1` on Slide 2 and `doc_02::Fig. 1` (`51.2 ms`) on Slide 3
        s4_short_case = s4_root / "short_case.json"
        s4_short_case.write_text(
            json.dumps({
                "case_id": "bench-v3-short-multidoc",
                "papers": ["sub_a/paper.pdf", "sub_b/paper.pdf"],
                "template_pptx": "最终汇报 模板.pptx",
                "constraints": {"exact_slide_count": 4, "duration_minutes": 5, "language": "en"},
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        s4_spec = {
            "deck_title": "DCSA & Cross-Node Compression: 4-Slide Multi-Paper Synthesis",
            "language": "en",
            "duration_minutes": 5,
            "slides": [
                {
                    "narrative_role": "cover",
                    "assertion_title": "Dual-Channel Sparse Attention & Cross-Node Synthesis",
                    "subtitle": "4-Slide Flash Talk | Multi-Document Scoped Evidence",
                    "bullets": [],
                    "evidence_links": [{"doc_id": "doc_01", "source_file": str(doc_a), "section": "Title", "page": 1}],
                },
                {
                    "narrative_role": "method_overview",
                    "assertion_title": "Single-Node Mechanism: Local Window (w = 512) Cuts Router Step by -12.0 ms (Fig. 1)",
                    "bullets": [
                        "Dual-channel router bounds residual drift to -3.4e-4 across streaming layers",
                        "Kernel fusion reduces per-step routing time by -12.0 ms",
                    ],
                    "visual": {"visual_id": "doc_01::Fig. 1", "doc_id": "doc_01", "evidence_kind": "schematic_conceptual"},
                    "evidence_links": [{"doc_id": "doc_01", "source_file": str(doc_a), "section": "2. Proposed Method", "page": 1, "figure_or_table_id": "Fig. 1"}],
                },
                {
                    "narrative_role": "key_results",
                    "assertion_title": "Multi-Doc Results: 38.5 ms Single-Node and 51.2 ms Multi-Node Latency (Fig. 1)",
                    "bullets": [
                        "Single-node DCSA reaches 94.2% ± 0.4% accuracy at 38.5 ms (n = 48 tasks)",
                        "Companion multi-node compression reaches 51.2 ms median latency and 91.6% accuracy",
                    ],
                    "visual": {"visual_id": "doc_02::Fig. 1", "doc_id": "doc_02", "evidence_kind": "experimental_data"},
                    "evidence_links": [
                        {"doc_id": "doc_01", "source_file": str(doc_a), "section": "4. Results and Ablation", "page": 2, "figure_or_table_id": "Fig. 2"},
                        {"doc_id": "doc_02", "source_file": str(doc_b), "section": "1. Empirical Measurements", "page": 1, "figure_or_table_id": "Fig. 1"},
                    ],
                },
                {
                    "narrative_role": "conclusion_takeaways",
                    "assertion_title": "Scope & Takeaways: +4.2 ms Adversarial Overhead Within 12.4 GB Memory",
                    "bullets": [
                        "Random-permutation bitstreams add 4.2 ms routing cost (1.1% accuracy gain)",
                        "Delivers 94.2% accuracy within 12.4 GB peak GPU memory at 64k context",
                    ],
                    "evidence_links": [{"doc_id": "doc_01", "source_file": str(doc_a), "section": "6. Conclusion", "page": 3}],
                },
            ],
        }
        s4_spec_p = s4_work / "deck_spec.json"
        s4_spec_p.write_text(json.dumps(s4_spec, ensure_ascii=False, indent=2), encoding="utf-8")
        r4_build = run_pipeline(s4_short_case, s4_work, s4_out, spec_path=s4_spec_p)
        numbered_grid_exists = bool(r4_build.get("overview_grid_png")) and Path(str(r4_build["overview_grid_png"])).is_file()

        # Negative Check 9A (same-number / wrong-metric+unit: `62.5% accuracy` when `62.5` only occurs as `ms` latency!)
        # Negative Check 9B (wrong-document citation: `51.2 ms` from `doc_02` cited on a slide linked ONLY to `doc_01`!)
        wrong_claim_pptx = s4_work / "wrong_claims_test.pptx"
        shutil.copy2(s4_out / "presentation.pptx", wrong_claim_pptx)
        w_prs = Presentation(str(wrong_claim_pptx))
        for shp in w_prs.slides[3].shapes:
            if getattr(shp, "has_text_frame", False) and shp != w_prs.slides[3].shapes.title:
                shp.text_frame.text = "DCSA achieves 62.5% accuracy and 51.2 ms cluster latency."
                break
        w_prs.save(str(wrong_claim_pptx))
        wrong_claim_audit = audit_deck_and_evidence(
            pptx_path=wrong_claim_pptx,
            evidence_map_path=s4_out / "slide_evidence_map.json",  # Slide 4 cites ONLY `doc_01`!
            paper_evidence_path=s4_work / "paper_evidence.json",
        )
        unv_toks = " | ".join(wrong_claim_audit["checks"]["quantitative_number_and_unit_traceability"]["unverified_tokens"])
        wrong_unit_and_doc_rejected = ("62.5%" in unv_toks) and ("51.2 ms" in unv_toks)

        # Flagged region crop test: add an overlapping shape on a diagnostic copy and run `render_and_audit_pipeline`
        flag_dir = root / "s4_flagged_crop_test"
        flag_dir.mkdir(parents=True, exist_ok=True)
        overlap_pptx = flag_dir / "overlap_test.pptx"
        shutil.copy2(s4_out / "presentation.pptx", overlap_pptx)
        o_prs = Presentation(str(overlap_pptx))
        tb1 = o_prs.slides[1].shapes.add_textbox(Inches(2.0), Inches(2.2), Inches(4.0), Inches(1.8))
        tb1.text_frame.text = "Intentional overlap box A for crop export verification"
        tb2 = o_prs.slides[1].shapes.add_textbox(Inches(2.2), Inches(2.3), Inches(4.0), Inches(1.8))
        tb2.text_frame.text = "Intentional overlap box B for crop export verification"
        o_prs.save(str(overlap_pptx))
        flag_rep = render_and_audit_pipeline(
            pptx_path=overlap_pptx,
            output_dir=flag_dir,
            evidence_map_path=s4_out / "slide_evidence_map.json",
            paper_evidence_path=s4_work / "paper_evidence.json",
        )
        flagged_crops_created = len(flag_rep.get("flagged_crops", [])) >= 1 and Path(flag_rep["flagged_crops"][0]["crop_path"]).is_file()

        results["suite_4_discovery_multicolumn_occurrence_and_short_talk"] = {
            "passed": (
                discovery_unicode_and_duration_ok
                and missing_tmpl_not_substituted
                and colliding_detected
                and borderless_tbl2_extracted
                and repeated_row_occurrences_kept
                and short_talk_retains_result
                and bool(r4_build["audit_passed"])
                and numbered_grid_exists
                and wrong_unit_and_doc_rejected
                and flagged_crops_created
            ),
            "unicode_filename_and_compound_duration_ok": discovery_unicode_and_duration_ok,
            "missing_declared_template_blocked_decoy": missing_tmpl_not_substituted,
            "colliding_fig1_and_borderless_table_extracted": colliding_detected and borderless_tbl2_extracted,
            "repeated_table_row_occurrences_preserved": repeated_row_occurrences_kept,
            "four_slide_talk_retains_result_and_exact_300s": short_talk_retains_result,
            "multidoc_short_talk_audit_passed": r4_build["audit_passed"],
            "multidoc_audit_issues": r4_build["issues"],
            "same_number_wrong_unit_and_wrong_doc_rejected": wrong_unit_and_doc_rejected,
            "numbered_contact_sheet_and_flagged_crops_verified": numbered_grid_exists and flagged_crops_created,
        }

        # =====================================================================
        # SUITE 5: Encrypted PDF & Unreadable Scanned PDF Boundary Guards
        # =====================================================================
        s5_in = root / "s5_input"
        s5_work = root / "s5_work"
        s5_out = root / "s5_output"
        s5_in.mkdir(parents=True, exist_ok=True)
        enc_pdf = s5_in / "locked_paper.pdf"
        edoc = fitz.open()
        ep = edoc.new_page()
        ep.insert_text((72, 72), "Confidential locked manuscript")
        edoc.save(str(enc_pdf), encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="own123", user_pw="usr123")
        edoc.close()

        enc_case_p = s5_in / "enc_case.json"
        enc_case_p.write_text(json.dumps({"case_id": "bench-v3-enc", "paper_path": "locked_paper.pdf", "slide_count": 4}), encoding="utf-8")
        r5_enc = run_pipeline(enc_case_p, s5_work, s5_out)
        res5_enc = json.loads((s5_out / "result.json").read_text(encoding="utf-8"))
        enc_guard_ok = (
            r5_enc["paper_status"] == "encrypted_unreadable"
            and res5_enc.get("status") == "unverifiable"
            and any(u.get("issue_type") == "encrypted_pdf_unreadable" for u in res5_enc.get("uncertainty", []))
        )

        # Unreadable scanned PDF (tiny page marker "1" + raster image, OCR unavailable -> `unreadable_scanned_no_ocr`!)
        scan_in = root / "s5_scan_in"
        scan_work = root / "s5_scan_work"
        scan_out = root / "s5_scan_out"
        scan_in.mkdir(parents=True, exist_ok=True)
        scan_pdf = scan_in / "scanned_no_text.pdf"
        sdoc = fitz.open()
        sp = sdoc.new_page(width=595, height=842)
        sp.insert_text((295, 815), "1", fontname="helv", fontsize=9)  # misleading small page-number text layer!
        sp.insert_image(fitz.Rect(60, 80, 535, 760), stream=_make_sample_png_bytes(480, 640, "Scanned Page Raster"))
        sdoc.save(str(scan_pdf))
        sdoc.close()

        scan_bundle = extract_paper_bundle([scan_pdf], work_dir=scan_work, ocr_tool={"available": False, "argv": []})
        scan_case_p = scan_in / "scan_case.json"
        scan_case_p.write_text(json.dumps({"case_id": "bench-v3-scan", "paper_path": "scanned_no_text.pdf", "slide_count": 4}), encoding="utf-8")
        # Force unavailable OCR in run_pipeline verification
        (scan_work / "paper_evidence.json").unlink(missing_ok=True)
        scan_guard_ok = (
            scan_bundle["status"] == "unreadable_scanned_no_ocr"
            and scan_bundle["documents"][0]["status"] == "unreadable_scanned_no_ocr"
        )

        results["suite_5_encrypted_and_unreadable_scanned_guards"] = {
            "passed": enc_guard_ok and scan_guard_ok,
            "encrypted_pdf_unverifiable": enc_guard_ok,
            "scanned_without_ocr_unreadable_status": scan_guard_ok,
        }

        elapsed_s = round(time.perf_counter() - t0, 2)
        all_ok = all(v["passed"] for v in results.values())
        return {
            "all_passed": all_ok,
            "suites_passed": f"{sum(1 for v in results.values() if v['passed'])}/{len(results)}",
            "elapsed_seconds": elapsed_s,
            "kept_artifacts_dir": str(keep_dir) if keep_dir else None,
            "suites": results,
        }
    finally:
        if managed_tmp is not None:
            shutil.rmtree(managed_tmp, ignore_errors=True)


def generate_example_fixtures(target_dir: Path) -> dict[str, str]:
    """Materialize `sample_paper.pdf` and `institutional_template.pptx` matching `examples/minimal_case_example.json`."""
    target_dir.mkdir(parents=True, exist_ok=True)
    paper_p = target_dir / "sample_paper.pdf"
    tmpl_p = target_dir / "institutional_template.pptx"
    _create_synthetic_2col_paper_pdf(paper_p)
    _create_widescreen_template_with_samples(tmpl_p)
    ex_case = SCRIPT_DIR.parent / "examples" / "minimal_case_example.json"
    out_case = target_dir / "case.json"
    if ex_case.is_file():
        shutil.copy2(ex_case, out_case)
    return {"sample_paper_pdf": str(paper_p), "institutional_template_pptx": str(tmpl_p), "case_json": str(out_case)}


def main() -> int:
    ap = argparse.ArgumentParser(description="Run v3.0 synthetic end-to-end & release regression benchmark")
    ap.add_argument("--keep-dir", type=Path, default=None, help="Optional scratch directory outside submission pkg to retain test previews")
    ap.add_argument("--generate-example-fixtures", type=Path, default=None, help="Materialize sample_paper.pdf & institutional_template.pptx in target scratch dir")
    args = ap.parse_args()
    if args.generate_example_fixtures is not None:
        info = generate_example_fixtures(args.generate_example_fixtures)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    keep_dir=args.keep_dir.resolve() if args.keep_dir else None
    if keep_dir is not None and keep_dir.exists() and any(keep_dir.iterdir()):
        keep_dir=Path(tempfile.mkdtemp(prefix="repeat_",dir=keep_dir))
    summary = run_benchmark(keep_dir=keep_dir)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
