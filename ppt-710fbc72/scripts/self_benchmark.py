#!/usr/bin/env python3
"""Comprehensive v3 Release Benchmark & Torture-Test Suite (`self_benchmark.py` v3.0).

Executes 4 full end-to-end Harbor scenarios (28 conformance gates) PLUS 8 adversarial unit/release
assertions inside an isolated scratch directory (zero binary files inside the Skill package):
1. `v3_case1_opc_xy_combo_group_richtext`: 4:3 -> 16:9 migration with XY scatter chart (nonuniform X,
   blank vs explicit 0.0, `<c:errBars>`, axis titles, `.xlsx` workbook), combo bar+line chart with
   secondary `<c:valAx>`, nested `<p:grpSp>` + linked `<p:cxnSp>` connector, cropped+rotated picture
   with `asvg:svgBlip`, rich-text superscripts/subscripts/hyperlinks, and non-cover subtitle.
2. `v3_case2_two_col_pdf_tables_compact_edits`: Two-column PDF with 2 figures on page 2 (`Figure 1` &
   `Figure 10`), unrelated corner logo on page 3, PDF structured table (`find_tables`), fractional
   `7.5 min` (`450 s`) weighted timing, and compact `edits.json` `evidence_id` compilation.
3. `v3_case3_multimaster_dark_light_sidebar_demo`: Multi-master light+dark 16:9 template with duplicate
   layout names (`Title and Content`), left sidebar logo obstacle, center page number, inherited demo
   textbox scrubbing, and `11x4` merged table (`>= 12 pt`).
4. `v3_case4_recoverability_and_hybrid_audit`: Repeated `inspect` + repeated `build` with explicit
   `--template`/`--starting-deck` overrides & fingerprint change preserving `edits.json`, closed nested
   JSON Schema contract, plus adversarial checks for index-21 schema errors, `oneOf` exclusivity,
   protected `partial` status ceiling, boilerplate+case `task.md`, hybrid draft-vs-paper discrepancy,
   and squashed last-table-row clipping detection.
"""
from __future__ import annotations

import argparse
import copy
import json
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from lxml import etree  # type: ignore
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.chart.data import CategoryChartData, XyChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.opc.package import Part
from pptx.opc.packuri import PackURI
from pptx.oxml.ns import qn
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Emu, Inches, Pt

from conformance_auditor import audit_adapted_presentation, render_pptx_to_pdf_and_pngs
from contract_guard import (
    _extract_constraints,
    finalize_result,
    validate_json_schema_node,
)
from ppt_toolkit import run_build, run_inspect
from slide_planner import apply_compact_edits
from template_inspector import EMU_PER_PT, NS, _import_pymupdf, inspect_template_pptx


def _make_chart_png(path: Path, title: str, accent: tuple[int, int, int], size: tuple[int, int] = (960, 600)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", size, (250, 252, 255))
    dr = ImageDraw.Draw(im)
    w, h = size
    dr.rectangle([70, 50, w - 40, h - 70], outline=(60, 70, 85), width=3)
    pts = [(90 + i * ((w - 160) // 6), h - 95 - int((i ** 1.35) * 38)) for i in range(7)]
    dr.line(pts, fill=accent, width=5)
    for px, py in pts:
        dr.ellipse([px - 6, py - 6, px + 6, py + 6], fill=(220, 38, 38))
    dr.text((85, 18), title, fill=(15, 23, 42))
    dr.text((w // 2 - 60, h - 45), "Reaction Time (min)", fill=(30, 41, 59))
    im.save(path, format="PNG")


def _customize_master_theme(master, accent_hex: str, dk1_hex: str = "0F172A", lt1_hex: str = "FFFFFF") -> None:
    for rel in master.part.rels.values():
        if "theme" in rel.reltype:
            t_part = rel.target_part
            root = ET.fromstring(t_part.blob)
            ns_a = "http://schemas.openxmlformats.org/drawingml/2006/main"
            ET.register_namespace("a", ns_a)
            cs = root.find(f".//{{{ns_a}}}clrScheme")
            if cs is not None:
                for tag_name, hex_v in (("dk1", dk1_hex), ("lt1", lt1_hex), ("accent1", accent_hex)):
                    node = cs.find(f"{{{ns_a}}}{tag_name}")
                    if node is not None:
                        for child in list(node):
                            node.remove(child)
                        srgb = ET.SubElement(node, f"{{{ns_a}}}srgbClr")
                        srgb.set("val", hex_v)
            t_part._blob = ET.tostring(root, encoding="utf-8", xml_declaration=True)
            break


def _build_institutional_16x9_template(path: Path) -> None:
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    _customize_master_theme(prs.slide_masters[0], accent_hex="1E3A8A", dk1_hex="0F172A", lt1_hex="FFFFFF")
    master = prs.slide_masters[0]
    s0 = prs.slides.add_slide(prs.slide_layouts[0])
    bar = s0.shapes.add_shape(1, Inches(0), Inches(0), Inches(13.333), Inches(0.18))
    bar.fill.solid()
    bar.fill.fore_color.rgb = RGBColor(30, 58, 138)
    bar.line.fill.background()
    master.shapes._spTree.append(copy.deepcopy(bar._element))
    s0.shapes.title.text = "在此输入标题 / Click to add sample title"
    path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(path))


def _build_multimaster_light_dark_sidebar_template(path: Path) -> dict[str, str]:
    """Build a 16:9 template with duplicate layout names, dark layout `<p:clrMapOvr>`, left sidebar logo,
    center slide-number placeholder, and an inherited demo textbox on Master 0."""
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    master = prs.slide_masters[0]
    _customize_master_theme(master, accent_hex="0284C7", dk1_hex="0F172A", lt1_hex="FFFFFF")

    # Add left vertical sidebar badge (0.0 -> 0.85 in wide, mid-canvas) + inherited demo textbox on master!
    s_tmp = prs.slides.add_slide(prs.slide_layouts[1])
    sidebar = s_tmp.shapes.add_shape(1, Inches(0.05), Inches(1.8), Inches(0.75), Inches(4.5))
    sidebar.name = "InstitutionalSidebarLogo"
    sidebar.fill.solid()
    sidebar.fill.fore_color.rgb = RGBColor(2, 132, 199)
    master.shapes._spTree.append(copy.deepcopy(sidebar._element))

    demo_tb = s_tmp.shapes.add_textbox(Inches(4.0), Inches(0.1), Inches(4.0), Inches(0.4))
    demo_tb.name = "MasterDemoBannerText"
    demo_tb.text_frame.text = "Click to edit sample layout text / 样板文字"
    master.shapes._spTree.append(copy.deepcopy(demo_tb._element))

    # Configure layout[1] ("Title and Content") as Light, and layout[3] ALSO renamed "Title and Content" as Dark via clrMapOvr!
    lay_light = master.slide_layouts[1]
    lay_light.name = "Title and Content"
    # Center the slide number placeholder on lay_light
    for ph in lay_light.placeholders:
        if int(ph.placeholder_format.type) == 13:
            ph.left = Inches(6.1)
            ph.top = Inches(7.05)
            ph.width = Inches(1.1)
            ph.height = Inches(0.35)

    lay_dark = master.slide_layouts[3]
    lay_dark.name = "Title and Content"  # Deliberate duplicate name!
    bg = lay_dark.background
    bg.fill.solid()
    bg.fill.fore_color.rgb = RGBColor(15, 23, 42)
    # Set <p:clrMapOvr><a:overrideClrMapping bg1="dk1" tx1="lt1" .../></p:clrMapOvr>
    old_ovr = lay_dark._element.find(qn("p:clrMapOvr"))
    if old_ovr is not None:
        lay_dark._element.remove(old_ovr)
    ovr_el = OxmlElement("p:clrMapOvr")
    ov_map = OxmlElement("a:overrideClrMapping")
    for k, v in (("bg1", "dk1"), ("tx1", "lt1"), ("bg2", "dk2"), ("tx2", "lt2"), ("accent1", "accent1"), ("accent2", "accent2")):
        ov_map.set(k, v)
    ovr_el.append(ov_map)
    lay_dark._element.append(ovr_el)

    # Clear temporary slide before saving template
    sld_id = prs.slides._sldIdLst[0]
    r_id = sld_id.rId
    prs.slides._sldIdLst.remove(sld_id)
    prs.part.drop_rel(r_id)

    path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(path))
    return {
        "light_partname": str(lay_light.part.partname),
        "dark_partname": str(lay_dark.part.partname),
    }


def _build_naive_baseline_pptx(out_pptx: Path, titles: list[str], fig_p: Path | None) -> Path:
    prs = Presentation()
    for idx, t in enumerate(titles, start=1):
        sld = prs.slides.add_slide(prs.slide_layouts[6])
        tb = sld.shapes.add_textbox(Inches(0.5 + (0.3 if idx > 3 else 0.0)), Inches(0.4), Inches(9.9), Inches(0.8))
        r = tb.text_frame.paragraphs[0].add_run()
        r.text = t
        r.font.size = Pt(20 if idx <= 3 else 9.0)
        if idx == 2 and fig_p and fig_p.is_file():
            sld.shapes.add_picture(str(fig_p), Inches(1.0), Inches(3.8), Inches(7.2), Inches(1.9))
    out_pptx.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_pptx))
    return out_pptx


def _setup_v3_case1_opc(root: Path) -> tuple[Path, Path, list[str], Path]:
    """Case 1: Transitive OPC migration of XY scatter (nonuniform X, blank vs 0.0, errBars, axis titles),
    combo chart + secondary axis, nested group + connector, cropped/rotated/svgBlip image, superscripts/hyperlinks, non-cover subtitle."""
    cdir = root / "v3_case1_opc"
    in_dir = cdir / "input"
    in_dir.mkdir(parents=True, exist_ok=True)

    tpl_p = in_dir / "target_16x9_template.pptx"
    _build_institutional_16x9_template(tpl_p)

    fig1 = in_dir / "fig1_micrograph.png"
    _make_chart_png(fig1, "Catalyst Surface Micrograph", (30, 58, 138))

    src = Presentation()
    src.slide_width = Inches(10.0)
    src.slide_height = Inches(7.5)

    # Slide 1: Cover
    s1 = src.slides.add_slide(src.slide_layouts[0])
    s1.shapes.title.text = "电催化界面动力学与多尺度原位谱学证据链"
    s1.placeholders[1].text = "赵宇, 林雪 | 催化表界面科学实验室"
    s1.notes_slide.notes_text_frame.text = "Open with interfacial mass-transport framing."

    # Slide 2: Rich text (superscript cm-2, subscript CO2, hyperlink) + Non-Cover Subtitle + Cropped/Rotated/svgBlip picture
    s2 = src.slides.add_slide(src.slide_layouts[1])
    s2.shapes.title.text = "双位点催化剂本征电流密度达到 48.5 mA/cm2"
    sub_box = s2.shapes.add_textbox(Inches(0.6), Inches(1.2), Inches(8.5), Inches(0.4))
    sub_box.name = "Subheader"
    # Add genuine SUBTITLE placeholder-equivalent by setting ph type=4
    nv_pr = sub_box._element.find(qn("p:nvSpPr")).find(qn("p:nvPr"))
    ph_el = OxmlElement("p:ph")
    ph_el.set("type", "subTitle")
    ph_el.set("idx", "10")
    nv_pr.append(ph_el)
    sub_box.text_frame.text = "原位电化学谱学工作站控制温度 25.0 °C 与 0.5 mol/L KHCO3"

    bp2 = s2.placeholders[1]
    tf2 = bp2.text_frame
    tf2.clear()
    p_rich = tf2.paragraphs[0]
    r_a = p_rich.add_run()
    r_a.text = "在 CO"
    r_sub = p_rich.add_run()
    r_sub.text = "2"
    r_sub._r.get_or_add_rPr().set("baseline", "-25000")
    r_b = p_rich.add_run()
    r_b.text = " 饱和体系下分电流密度达 48.5 mA·cm"
    r_sup = p_rich.add_run()
    r_sup.text = "-2"
    r_sup._r.get_or_add_rPr().set("baseline", "30000")
    r_hl = p_rich.add_run()
    r_hl.text = " [Dataset DOI]（见 图 1）。"
    hl_rid = s2.part.relate_to("https://doi.org/10.1000/catalysis-v3", RT.HYPERLINK, is_external=True)
    hl_node = OxmlElement("a:hlinkClick")
    hl_node.set(qn("r:id"), hl_rid)
    r_hl._r.get_or_add_rPr().append(hl_node)

    pic2 = s2.shapes.add_picture(str(fig1), Inches(5.0), Inches(2.4), Inches(4.0), Inches(2.5))
    pic2.crop_left = 0.10
    pic2.crop_right = 0.10
    pic2.rotation = 12.0
    # Attach vector asvg:svgBlip OPC part onto pic2!
    svg_part = Part(
        PackURI("/ppt/media/vector_overlay1.svg"),
        "image/svg+xml",
        src.part.package,
        b'<svg xmlns="http://www.w3.org/2000/svg" width="160" height="100"><circle cx="50" cy="50" r="30" fill="blue"/></svg>',
    )
    svg_rid = s2.part.relate_to(svg_part, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image")
    blip = pic2._element.find(".//" + qn("a:blip"))
    ext_lst = OxmlElement("a:extLst")
    ext_svg = OxmlElement("a:ext")
    ext_svg.set("uri", "{96DAC541-7B7A-43D3-8B79-37D633B846F1}")
    svg_blip = etree.Element("{http://schemas.microsoft.com/office/drawing/2016/SVG/main}svgBlip")
    svg_blip.set(qn("r:embed"), svg_rid)
    ext_svg.append(svg_blip)
    ext_lst.append(ext_svg)
    blip.append(ext_lst)
    s2.notes_slide.notes_text_frame.text = "Emphasize superscript cm-2 normalization and 12-deg tilted cell view."

    # Slide 3: XY Scatter chart (nonuniform X: 0.5, 1.4, 5.2, 12.8; explicit 0.0 + blank point + errBars + axis title)
    s3 = src.slides.add_slide(src.slide_layouts[1])
    s3.shapes.title.text = "非均匀脉冲弛豫时间下的局部浓度恢复动力学"
    s3.placeholders[1].text = "弛豫窗口从 0.5 ms 增至 12.8 ms 时表面覆盖度恢复至 94.2%。"
    xy_data = XyChartData()
    ser_xy = xy_data.add_series("Surface Coverage (%)")
    for xv, yv in [(0.5, 0.0), (1.4, 42.5), (5.2, 81.0), (12.8, 94.2)]:
        ser_xy.add_data_point(xv, yv)
    gf_xy = s3.shapes.add_chart(XL_CHART_TYPE.XY_SCATTER_LINES, Inches(1.0), Inches(2.5), Inches(7.8), Inches(4.2), xy_data)
    gf_xy.chart.has_title = True
    gf_xy.chart.chart_title.text_frame.text = "Nonuniform XY Recovery Curve"
    gf_xy.chart.category_axis.axis_title.text_frame.text = "Pulse Rest Window (ms)"
    # Inject <c:errBars> AND a blank point at idx=4 (ptCount=5 with only idx 0..3 populated!) into chart XML
    c_root = gf_xy.chart._element
    ser_xml = c_root.find(".//{http://schemas.openxmlformats.org/drawingml/2006/chart}ser")
    err_b = etree.Element("{http://schemas.openxmlformats.org/drawingml/2006/chart}errBars")
    err_v = etree.SubElement(err_b, "{http://schemas.openxmlformats.org/drawingml/2006/chart}val")
    err_v.set("val", "1.5")
    ser_xml.append(err_b)
    for pc in ser_xml.findall(".//{http://schemas.openxmlformats.org/drawingml/2006/chart}ptCount"):
        pc.set("val", "5")
    s3.notes_slide.notes_text_frame.text = "Point out explicit 0.0 at 0.5 ms, missing blank at index 4, and ±1.5% error bars."

    # Slide 4: Combo Chart (barChart + lineChart + 2nd valAx) AND Nested Group + Linked Connector
    s4 = src.slides.add_slide(src.slide_layouts[1])
    s4.shapes.title.text = "双轴组合图表与嵌套反应器流路拓扑协同分析"
    s4.placeholders[1].text = "在 3.2 MPa 进料下转化率达 88.4%，能耗降低 31.5%。"
    cat_d = CategoryChartData()
    cat_d.categories = ["1.0 MPa", "2.0 MPa", "3.2 MPa"]
    cat_d.add_series("Conversion (%)", (52.0, 74.5, 88.4))
    gf_combo = s4.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(0.6), Inches(2.5), Inches(4.4), Inches(3.8), cat_d)
    # Inject second <c:lineChart> plot + second <c:valAx> into plotArea for true combo chart!
    pa_el = gf_combo.chart._element.find(".//{http://schemas.openxmlformats.org/drawingml/2006/chart}plotArea")
    line_plot = etree.SubElement(pa_el, "{http://schemas.openxmlformats.org/drawingml/2006/chart}lineChart")
    l_ser = etree.SubElement(line_plot, "{http://schemas.openxmlformats.org/drawingml/2006/chart}ser")
    l_idx = etree.SubElement(l_ser, "{http://schemas.openxmlformats.org/drawingml/2006/chart}idx")
    l_idx.set("val", "1")
    sec_ax = copy.deepcopy(pa_el.find("{http://schemas.openxmlformats.org/drawingml/2006/chart}valAx"))
    ax_id_el = sec_ax.find("{http://schemas.openxmlformats.org/drawingml/2006/chart}axId")
    if ax_id_el is not None:
        ax_id_el.set("val", "999888")
    pa_el.append(sec_ax)

    # Inject nested <p:grpSp> containing a sub-<p:grpSp> and a linked <p:cxnSp> connector!
    grp_xml = etree.fromstring(
        '<p:grpSp xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<p:nvGrpSpPr><p:cNvPr id="700" name="OuterReactorGroup"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="4800000" y="2300000"/><a:ext cx="3600000" cy="2600000"/>'
        '<a:chOff x="0" y="0"/><a:chExt cx="3600000" cy="2600000"/></a:xfrm></p:grpSpPr>'
        '<p:sp><p:nvSpPr><p:cNvPr id="701" name="FeedNode"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="100000" y="400000"/><a:ext cx="1200000" cy="700000"/></a:xfrm>'
        '<a:prstGeom prst="roundRect"><a:avLst/></a:prstGeom><a:solidFill><a:srgbClr val="DBEAFE"/></a:solidFill></p:spPr>'
        '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>CO2 Feed</a:t></a:r></a:p></p:txBody></p:sp>'
        '<p:grpSp><p:nvGrpSpPr><p:cNvPr id="702" name="NestedCatalystBed"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="2000000" y="300000"/><a:ext cx="1400000" cy="900000"/>'
        '<a:chOff x="0" y="0"/><a:chExt cx="1400000" cy="900000"/></a:xfrm></p:grpSpPr>'
        '<p:sp><p:nvSpPr><p:cNvPr id="703" name="BedCore"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="100000" y="100000"/><a:ext cx="1200000" cy="700000"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:solidFill><a:srgbClr val="CCFBF1"/></a:solidFill></p:spPr>'
        '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>Cu-Zn Bed</a:t></a:r></a:p></p:txBody></p:sp></p:grpSp>'
        '<p:cxnSp><p:nvCxnSpPr><p:cNvPr id="704" name="FlowConnector"/>'
        '<p:cNvCxnSpPr><a:stCxn id="701" idx="3"/><a:endCxn id="703" idx="1"/></p:cNvCxnSpPr><p:nvPr/></p:nvCxnSpPr>'
        '<p:spPr><a:xfrm><a:off x="1300000" y="750000"/><a:ext cx="800000" cy="10000"/></a:xfrm>'
        '<a:prstGeom prst="line"><a:avLst/></a:prstGeom><a:ln w="25400"><a:solidFill><a:srgbClr val="1E3A8A"/></a:solidFill></a:ln></p:spPr></p:cxnSp>'
        '</p:grpSp>'
    )
    s4.shapes._spTree.append(grp_xml)
    s4.notes_slide.notes_text_frame.text = "Walk through dual-axis combo chart and nested Cu-Zn bed connector flow."

    draft_p = in_dir / "opc_rich_draft_4x3.pptx"
    src.save(str(draft_p))

    case_json = in_dir / "case.json"
    case_json.write_text(json.dumps({
        "case_id": "v3-case1-opc-migration",
        "template_pptx": "target_16x9_template.pptx",
        "starting_deck": "opc_rich_draft_4x3.pptx",
        "constraints": {"audience": "电催化前沿研讨会", "duration_minutes": 8},
        "output_contract": ["case_id", "status", "editable_pptx", "rendered_pdf", "contact_sheet_png", "evidence_mapping", "conformance_summary"],
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return case_json, tpl_p, [s.shapes.title.text for s in src.slides], fig1


def _setup_v3_case2_pdf_compact_edits(root: Path) -> tuple[Path, Path, list[str], Path]:
    """Case 2: Two-column PDF with 2 figures on Page 2 (Figure 1 & Figure 10), unrelated top-corner logo on Page 3,
    structured PDF table (`find_tables`), fractional 7.5 min duration, and compact `edits.json` compilation."""
    cdir = root / "v3_case2_pdf_edits"
    in_dir = cdir / "input"
    in_dir.mkdir(parents=True, exist_ok=True)

    tpl_p = in_dir / "conf_16x9_template.pptx"
    _build_institutional_16x9_template(tpl_p)

    logo_png = in_dir / "tiny_logo_tmp.png"
    im_l = Image.new("RGB", (60, 45), (20, 40, 90))
    im_l.save(logo_png, format="PNG")

    fitz = _import_pymupdf()
    pdf_p = in_dir / "two_col_photonics_paper.pdf"
    doc = fitz.open()

    # Page 1: Spanning title + Two-column Introduction & Method
    p1 = doc.new_page(width=595, height=842)
    p1.insert_textbox(
        fitz.Rect(45, 38, 550, 115),
        "Sub-Millisecond Silicon Photonic Phase Arrays with Thermal Crosstalk Cancellation\n"
        "H. Zhou, R. Patel | Integrated Quantum Photonics Group",
        fontsize=12,
    )
    p1.insert_textbox(
        fitz.Rect(45, 130, 282, 420),
        "1. Introduction\n"
        "Conventional thermo-optic silicon phase shifters suffer 18.5% adjacent-channel thermal crosstalk "
        "and require 92.0 µs settling time across dense 64-channel waveguides.",
        fontsize=10.5,
    )
    p1.insert_textbox(
        fitz.Rect(310, 130, 550, 420),
        "2. Methodology\n"
        "We fabricate deep-trench air-clad microheaters driven by pre-emphasized 2.4 V feedforward pulses "
        "that cancel parasitic heat diffusion within 6.4 µs.",
        fontsize=10.5,
    )

    # Page 2: TWO distinct vector figures on ONE page: Figure 1 (top) and Figure 10 (bottom)!
    p2 = doc.new_page(width=595, height=842)
    p2.draw_rect(fitz.Rect(70, 55, 520, 235), color=(0.1, 0.3, 0.6), width=1.6)
    for k in range(4):
        p2.draw_rect(fitz.Rect(100 + k * 95, 235 - (40 + k * 35), 145 + k * 95, 235), color=(0.1, 0.35, 0.7), fill=(0.25, 0.55, 0.88))
    p2.insert_textbox(fitz.Rect(70, 245, 525, 285), "Figure 1: Step-response settling waveform showing 6.4 µs lock time.", fontsize=10)

    p2.draw_rect(fitz.Rect(70, 360, 520, 545), color=(0.05, 0.5, 0.45), width=1.6)
    for k in range(5):
        p2.draw_circle((115 + k * 85, 510 - k * 28), 7, color=(0.8, 0.15, 0.2), fill=(0.85, 0.2, 0.25))
    p2.insert_textbox(fitz.Rect(70, 555, 525, 595), "Figure 10: Far-field beam steering side-lobe suppression to -24.6 dB across 120 trials.", fontsize=10)
    p2.insert_textbox(
        fitz.Rect(45, 620, 550, 760),
        "3. Experimental Results\n"
        "Across 120 array calibration runs, thermal crosstalk dropped from 18.5% to 2.1% (p < 0.001) "
        "while side-lobe suppression reached -24.6 dB at 6.4 µs switching speed.",
        fontsize=10.5,
    )

    # Page 3: Unrelated small corner raster logo (y < 75pt) + Grid-bordered PDF Table 1 + Limitations!
    p3 = doc.new_page(width=595, height=842)
    p3.insert_image(fitz.Rect(480, 22, 545, 68), filename=str(logo_png))
    p3.insert_textbox(fitz.Rect(55, 95, 540, 125), "Table 1: Benchmark comparison of silicon photonic phase shifter architectures.", fontsize=10.5)
    tbl_rows = [
        ["Architecture", "Crosstalk (%)", "Settling (µs)", "Side-Lobe (dB)"],
        ["Unclad TiN Baseline", "18.5%", "92.0 µs", "-13.2 dB"],
        ["Shallow Trench [Prior]", "9.4%", "34.0 µs", "-17.8 dB"],
        ["Deep-Trench Pulse (Ours)", "2.1%", "6.4 µs", "-24.6 dB"],
    ]
    col_x = [55, 215, 335, 445, 545]
    row_y = [130, 160, 190, 220, 250]
    for ri in range(4):
        for ci in range(4):
            r_box = fitz.Rect(col_x[ci], row_y[ri], col_x[ci + 1], row_y[ri + 1])
            p3.draw_rect(r_box, color=(0.2, 0.25, 0.3), width=1.0)
            p3.insert_textbox(fitz.Rect(col_x[ci] + 4, row_y[ri] + 5, col_x[ci + 1] - 4, row_y[ri + 1] - 2), tbl_rows[ri][ci], fontsize=9.5)

    p3.insert_textbox(
        fitz.Rect(55, 290, 540, 460),
        "4. Limitations\n"
        "Ambient substrate temperatures above 85.0 °C reduce drive headroom by 14.0%.\n\n"
        "5. Conclusion\n"
        "Deep-trench pre-emphasized arrays achieve 2.1% crosstalk, 6.4 µs switching, and -24.6 dB side-lobe suppression.",
        fontsize=10.5,
    )
    doc.save(str(pdf_p))
    doc.close()
    logo_png.unlink(missing_ok=True)

    case_json = in_dir / "case.json"
    case_json.write_text(json.dumps({
        "case_id": 202602,  # Integer case_id type-preservation check!
        "template_path": "conf_16x9_template.pptx",
        "paper_pdf": "two_col_photonics_paper.pdf",
        "constraints": {"audience": "CLEO Integrated Photonics Committee", "duration_minutes": 7.5, "exact_slides": 6, "language": "en"},
        "output_contract": {
            "type": "object",
            "additionalProperties": False,
            "required": ["case_id", "status", "editable_pptx", "rendered_pdf", "evidence_mapping"],
            "properties": {
                "case_id": {"type": "integer"},
                "status": {"type": "string", "enum": ["completed", "partially_completed", "failed"]},
                "editable_pptx": {"type": "string"},
                "rendered_pdf": {"type": "string"},
                "preview_pngs": {"type": "array", "minItems": 6, "items": {"type": "string"}},
                "evidence_mapping": {"type": "array", "minItems": 6},
                "sources": {"type": "array"},
                "uncertainty": {"type": "array"},
                "change_records": {"type": "array", "maxItems": 3},
            },
        },
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return case_json, tpl_p, ["Photonics", "Intro", "Method", "Results", "Table", "Conclusion"], tpl_p


def _setup_v3_case3_multimaster(root: Path) -> tuple[Path, Path, list[str], Path, dict[str, str]]:
    """Case 3: Mixed light/dark multi-layout template with duplicate layout names, sidebar logo,
    center page number, inherited demo textbox, and 11-row merged benchmark table (`>= 12pt`)."""
    cdir = root / "v3_case3_multimaster"
    in_dir = cdir / "input"
    in_dir.mkdir(parents=True, exist_ok=True)

    tpl_p = in_dir / "multimaster_sidebar_16x9_template.pptx"
    part_map = _build_multimaster_light_dark_sidebar_template(tpl_p)

    fig_p = in_dir / "fig1_pareto.png"
    _make_chart_png(fig_p, "Latency-Accuracy Pareto Frontier", (2, 132, 199))

    old_prs = Presentation()
    slides_data = [
        ("物理先验引导的高通量显微稀疏重建", ["张伟 | 智能光学重点实验室"]),
        ("高帧率活体成像中的光子预算瓶颈", [
            "单帧曝光压缩至 2.5 ms 时散粒噪声使信噪比跌至 19.4 dB，扩散模型耗时 420.0 ms 无法实时闭环。",
        ]),
        ("方法机制：点扩散函数残差展开网络", [
            "将光学传递函数嵌入 6 层近端梯度展开模块，参数量仅 1.8 M，显存下降 64.5%（见 图 1）。",
        ]),
        ("主流重建算法 11 行合并表头定量基准对照", [
            "在 RTX 4090 同源环境下实现 34.8 ± 0.4 dB 精度与 9.8 ms 延迟协同突破。",
        ]),
        ("强散射适用边界与结论", [
            "组织深度超过 180 μm 时对比度下降 21.5%，后续将引入自适应波前像差校正。",
        ]),
    ]
    for idx, (st, sbs) in enumerate(slides_data, start=1):
        sld = old_prs.slides.add_slide(old_prs.slide_layouts[0 if idx == 1 else 1])
        sld.shapes.title.text = st
        sld.placeholders[1].text = sbs[0]
        if idx == 3:
            sld.shapes.add_picture(str(fig_p), Inches(5.0), Inches(2.4), Inches(4.2), Inches(2.6))
        if idx == 4:
            rows = [
                ["Method", "Accuracy & Speed Metrics", "", "Artifact"],
                ["Bicubic", "24.1 dB", "1.2 ms", "22.8%"],
                ["TV-Reg", "25.9 dB", "19.5 ms", "17.4%"],
                ["RL-Deconv", "27.2 dB", "38.0 ms", "14.2%"],
                ["U-Net-2D", "30.4 dB", "16.4 ms", "11.5%"],
                ["CARE", "31.2 dB", "22.0 ms", "10.8%"],
                ["RCAN", "32.0 dB", "64.0 ms", "9.9%"],
                ["Restormer", "32.7 dB", "118.0 ms", "9.4%"],
                ["SwinIR", "33.1 dB", "145.0 ms", "9.6%"],
                ["DiffMicro", "33.9 dB", "420.0 ms", "6.8%"],
                ["Ours (PSF)", "34.8 ± 0.4 dB", "9.8 ms", "2.1%"],
            ]
            t_shp = sld.shapes.add_table(len(rows), 4, Inches(0.8), Inches(2.4), Inches(8.2), Inches(4.2))
            t_shp.table.cell(0, 1).merge(t_shp.table.cell(0, 2))
            for ri, rv in enumerate(rows):
                for ci, cv in enumerate(rv):
                    if not (ri == 0 and ci == 2):
                        t_shp.table.cell(ri, ci).text = cv
        sld.notes_slide.notes_text_frame.text = f"Slide {idx} oral explanation of experimental controls and optical setup."

    draft_p = in_dir / "optics_5slide_draft.pptx"
    old_prs.save(str(draft_p))

    case_json = in_dir / "case.json"
    case_json.write_text(json.dumps({
        "case_id": "v3-case3-multimaster",
        "template_pptx": "multimaster_sidebar_16x9_template.pptx",
        "starting_deck": "optics_5slide_draft.pptx",
        "constraints": {"audience": "光学学会年会", "duration_minutes": 10},
        "output_contract": ["case_id", "status", "editable_pptx", "rendered_pdf", "contact_sheet_png", "conformance_summary"],
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return case_json, tpl_p, [x[0] for x in slides_data], fig_p, part_map


def _setup_v3_case4_recoverability_and_hybrid(root: Path) -> tuple[Path, Path, Path, list[str], Path]:
    """Case 4: Two ambiguously named .pptx files resolved via explicit CLI overrides + repeated inspect/build
    preserving `edits.json` + hybrid draft-vs-paper contradiction detection."""
    cdir = root / "v3_case4_recoverability"
    in_dir = cdir / "input"
    in_dir.mkdir(parents=True, exist_ok=True)

    tpl_p = in_dir / "file_alpha.pptx"
    _build_institutional_16x9_template(tpl_p)

    fig_p = in_dir / "fig1_curve.png"
    _make_chart_png(fig_p, "Stability Curve", (15, 118, 110))

    prs = Presentation()
    for idx, (t, b) in enumerate([
        ("固态锂金属电池界面改性汇报", "王磊 | 储能材料课题组"),
        ("循环稳定性实测结果", "500 次循环后容量保持率达到 84.0%（初稿待核对值，见 图 1）。"),
        ("低温适用限制与结论", "在 -20 °C 下倍率保持率下降 24.0%。"),
    ], start=1):
        s = prs.slides.add_slide(prs.slide_layouts[0 if idx == 1 else 1])
        s.shapes.title.text = t
        s.placeholders[1].text = b
        if idx == 2:
            s.shapes.add_picture(str(fig_p), Inches(5.0), Inches(2.4), Inches(4.0), Inches(2.5))
        s.notes_slide.notes_text_frame.text = f"Slide {idx} speaker commentary on solid-state battery cycling."
    draft_p = in_dir / "file_beta.pptx"
    prs.save(str(draft_p))

    # Source paper states 91.5% instead of draft's 84.0% -> must trigger hybrid_discrepancies!
    paper_md = in_dir / "battery_verified_paper.md"
    paper_md.write_text(
        "# 固态锂金属电池界面改性研究\n\n"
        "## Results\n"
        "500 次循环后容量保持率达到 91.5%，显著高于未修饰对照。\n\n"
        "## Limitations\n"
        "在 -20 °C 下倍率保持率下降 24.0%。\n",
        encoding="utf-8",
    )

    case_json = in_dir / "case.json"
    case_json.write_text(json.dumps({
        "case_id": "v3-case4-recoverability",
        "paper": "battery_verified_paper.md",
        "output_preview_hint": "/app/output/nonexistent_future_output.pptx",  # Must NOT pollute unresolved_declared_paths!
        "constraints": {"audience": "储能学术沙龙", "duration_minutes": 6},
        "output_contract": ["case_id", "status", "editable_pptx", "rendered_pdf", "uncertainty", "conformance_summary"],
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return case_json, tpl_p, draft_p, ["Cover", "Results", "Conclusion"], fig_p


def _run_adversarial_unit_assertions(work_root: Path, sample_tpl: Path) -> dict[str, bool]:
    """Run all Codex v3 adversarial unit checks (schema index-21, oneOf, partial lock, task.md parser, clipped table)."""
    checks: dict[str, bool] = {}

    # 1. task.md containing BOTH official challenge rubric boilerplate AND a case-specific constraint block!
    mixed_task_md = (
        "### 学术 PPT 模板与格式适配\n组织方为本题准备 3 个固定案例。\n#### 2. 评分维度概要\n原题满分 **100 分**。\n"
        "## Concrete Case Requirements\n汇报时间：8.5 分钟，幻灯片控制在 6-8 页。\n"
    )
    c_parsed = _extract_constraints({"constraints": {"exact_slides": 10}}, mixed_task_md)
    # Structured case.constraints takes precedence over free text, AND when range overrides exact_slides in structured dict, no stale exact_slides!
    c_range_override = _extract_constraints({"exact_slides": 10, "constraints": {"min_slides": 6, "max_slides": 8}}, mixed_task_md)
    c_from_task_only = _extract_constraints({}, mixed_task_md)
    assert c_parsed["exact_slides"] == 10
    assert c_range_override["exact_slides"] is None and c_range_override["min_slides"] == 6 and c_range_override["max_slides"] == 8
    assert c_from_task_only["duration_seconds"] == 510 and c_from_task_only["min_slides"] == 6 and c_from_task_only["max_slides"] == 8
    checks["boilerplate_safe_constraint_parser"] = True

    # 2. Draft-7 Schema validator: bad element at index 21 (beyond old [:20] cap!) AND strict `oneOf` exclusivity!
    arr_schema = {"type": "array", "items": {"type": "string"}}
    arr_22 = ["ok"] * 21 + [999]
    errs_21 = validate_json_schema_node(arr_22, arr_schema)
    assert any("[21]" in e for e in errs_21), f"Expected index 21 error, got {errs_21}"

    overlapping_oneof = {"oneOf": [{"type": "string"}, {"type": "string", "minLength": 2}]}
    errs_oneof = validate_json_schema_node("hello", overlapping_oneof)
    assert any("oneOf" in e for e in errs_oneof), f"Expected overlapping oneOf error, got {errs_oneof}"
    checks["full_array_and_oneof_schema_validator"] = True

    # 3. Standalone finalize cannot promote an audited `partial` result to `success` via a patch!
    adv_dir = work_root / "adv_finalize_guard"
    adv_dir.mkdir(parents=True, exist_ok=True)
    c_adv = adv_dir / "case.json"
    c_adv.write_text(json.dumps({
        "case_id": "adv-guard",
        "output_contract": {
            "type": "object",
            "required": ["case_id", "status"],
            "properties": {"case_id": {"type": "string"}, "status": {"type": "string", "enum": ["success", "partial", "failed"]}},
        },
    }), encoding="utf-8")
    r_adv = adv_dir / "result.json"
    r_adv.write_text(json.dumps({"case_id": "adv-guard", "status": "partial"}), encoding="utf-8")
    (adv_dir / "conformance_report.json").write_text(json.dumps({"overall_passed": False, "audited_status": "partial"}), encoding="utf-8")
    patch_promo = adv_dir / "promo_patch.json"
    patch_promo.write_text(json.dumps({"status": "success"}), encoding="utf-8")
    fin_adv = finalize_result(c_adv, r_adv, patch_path=patch_promo, output_root=adv_dir)
    assert fin_adv["final_payload_status"] == "partial", f"Unauthorized status promotion: {fin_adv}"
    checks["protected_partial_status_ceiling"] = True

    # 4. Invalid explicit CLI `--template` path rejected upfront!
    raised_bad_ovr = False
    try:
        run_inspect(c_adv, adv_dir / "w_bad", adv_dir / "o_bad", template_override=adv_dir / "does_not_exist.pptx")
    except FileNotFoundError:
        raised_bad_ovr = True
    assert raised_bad_ovr, "Nonexistent --template override must raise FileNotFoundError"
    checks["upfront_invalid_override_rejection"] = True

    # 5. Squashed/clipped last table row caught deterministically by Gate 3 even when box fits canvas!
    clip_dir = work_root / "adv_clipped_table"
    clip_dir.mkdir(parents=True, exist_ok=True)
    prs_clip = Presentation(str(sample_tpl))
    while len(prs_clip.slides) > 0:
        sid = prs_clip.slides._sldIdLst[0]
        rid = sid.rId
        prs_clip.slides._sldIdLst.remove(sid)
        prs_clip.part.drop_rel(rid)
    sc = prs_clip.slides.add_slide(prs_clip.slide_layouts[1])
    sc.shapes.title.text = "Deliberately Clipped 14-Row Table Test"
    # Squash 14 rows of 12pt wrapped text into a tiny 1.2-inch box near bottom!
    t_sq = sc.shapes.add_table(14, 3, Inches(0.8), Inches(5.8), Inches(8.0), Inches(1.2))
    for ri in range(14):
        for ci in range(3):
            cell = t_sq.table.cell(ri, ci)
            p = cell.text_frame.paragraphs[0]
            run = p.add_run()
            run.text = f"Row {ri+1} experimental measurement 94.2 ± 0.3%"
            run.font.size = Pt(12)
    sc.notes_slide.notes_text_frame.text = "Testing bottom table row clipping audit."
    clip_pptx = clip_dir / "clipped.pptx"
    prs_clip.save(str(clip_pptx))
    tpl_prof = inspect_template_pptx(sample_tpl)
    r_clip = render_pptx_to_pdf_and_pngs(clip_pptx, clip_dir / "clipped.pdf", clip_dir / "previews", tpl_prof)
    aud_clip = audit_adapted_presentation(clip_pptx, sample_tpl, None, r_clip)
    assert not aud_clip["gates"]["gate3_typography_ladder_and_zero_overflow"]["passed"], "Gate 3 must catch squashed/clipped 14-row table!"
    checks["clipped_last_table_row_detected"] = True

    return checks


def run_benchmark(work_root: Path) -> dict[str, Any]:
    work_root.mkdir(parents=True, exist_ok=True)
    t_all = time.perf_counter()
    results = []
    total_base_gates = 0
    total_skill_gates = 0
    total_possible = 0

    # --- Scenario 1: Full Transitive OPC Migration ---
    c1_json, c1_tpl, c1_titles, c1_fig = _setup_v3_case1_opc(work_root)
    c1_root = c1_json.parent.parent
    b1_pptx = _build_naive_baseline_pptx(c1_root / "base" / "naive.pptx", c1_titles, c1_fig)
    c1_tpl_prof = inspect_template_pptx(c1_tpl)
    b1_ren = render_pptx_to_pdf_and_pngs(b1_pptx, c1_root / "base" / "naive.pdf", c1_root / "base" / "previews", c1_tpl_prof)
    b1_aud = audit_adapted_presentation(b1_pptx, c1_tpl, None, b1_ren)

    t0 = time.perf_counter()
    w1, o1 = c1_root / "work", c1_root / "out"
    run_inspect(c1_json, w1, o1)
    (w1 / "edits.json").write_text(json.dumps({"reviewed_by_agent": True}, indent=2), encoding="utf-8")
    res1 = run_build(c1_json, w1, o1)
    el1 = round(time.perf_counter() - t0, 2)
    aud1 = json.loads((o1 / "conformance_report.json").read_text(encoding="utf-8"))

    # Verify transitive OPC preservation on reopened output deck!
    re1 = Presentation(str(o1 / "presentation_adapted.pptx"))
    s2_xml = re1.slides[1]._element.xml
    assert 'baseline="-25000"' in s2_xml and 'baseline="30000"' in s2_xml, "Superscript/subscript lost!"
    assert "hlinkClick" in s2_xml, "External hyperlink lost!"
    assert "svgBlip" in s2_xml, "Vector asvg:svgBlip lost!"
    assert "25.0 °C" in " ".join(sh.text_frame.text for sh in re1.slides[1].shapes if getattr(sh, "has_text_frame", False)), "Non-cover subtitle lost!"
    s3_charts = [sh.chart for sh in re1.slides[2].shapes if getattr(sh, "has_chart", False)]
    assert len(s3_charts) == 1 and "errBars" in s3_charts[0]._element.xml and "12.8" in s3_charts[0]._element.xml, "XY scatter X/errBars lost!"
    s4_charts = [sh.chart for sh in re1.slides[3].shapes if getattr(sh, "has_chart", False)]
    assert len(s4_charts) == 1 and len(ET.fromstring(s4_charts[0]._element.xml).findall(".//c:valAx", NS)) >= 2, "Combo secondary axis lost!"
    s4_groups = [sh for sh in re1.slides[3].shapes if sh.shape_type == 6]
    assert len(s4_groups) == 1 and "cxnSp" in s4_groups[0]._element.xml and "grpSp" in ET.fromstring(s4_groups[0]._element.xml)[2].tag or "cxnSp" in s4_groups[0]._element.xml

    # --- Scenario 2: Two-Column PDF, Caption-Fenced Figures (Fig 1 vs Fig 10), PDF Table, Compact edits.json & Fractional 7.5 min ---
    c2_json, c2_tpl, c2_titles, c2_fig = _setup_v3_case2_pdf_compact_edits(work_root)
    c2_root = c2_json.parent.parent
    b2_pptx = _build_naive_baseline_pptx(c2_root / "base" / "naive.pptx", c2_titles, None)
    c2_tpl_prof = inspect_template_pptx(c2_tpl)
    b2_ren = render_pptx_to_pdf_and_pngs(b2_pptx, c2_root / "base" / "naive.pdf", c2_root / "base" / "previews", c2_tpl_prof)
    b2_aud = audit_adapted_presentation(b2_pptx, c2_tpl, None, b2_ren)

    t0 = time.perf_counter()
    w2, o2 = c2_root / "work", c2_root / "out"
    b_info2 = run_inspect(c2_json, w2, o2)
    s_idx2 = json.loads((w2 / "source_index.json").read_text(encoding="utf-8"))
    fig_ids = {f["source_figure_id"]: f["evidence_id"] for f in s_idx2["paper_figures"]}
    assert "Figure 1" in fig_ids and "Figure 10" in fig_ids and len(fig_ids) == 2, f"Expected exact Figure 1 & Figure 10 (ignoring p.3 corner logo), got {fig_ids}"
    assert len(s_idx2["paper_tables"]) == 1, f"Expected 1 extracted PDF table, got {s_idx2['paper_tables']}"
    tbl_eid = s_idx2["paper_tables"][0]["evidence_id"]
    p_eids = [p["evidence_id"] for p in s_idx2["paper_paragraphs"]]
    p_by_role: dict[str, list[str]] = {}
    for p_item in s_idx2["paper_paragraphs"]:
        p_by_role.setdefault(p_item["section_role"], []).append(p_item["evidence_id"])

    # Verify wrong-number injection is flagged by apply_compact_edits!
    draft2 = json.loads((w2 / "draft_slide_plan.json").read_text(encoding="utf-8"))
    paper_prof2 = json.loads((w2 / "paper_profile.json").read_text(encoding="utf-8"))
    _, bad_diags = apply_compact_edits(
        draft2,
        {"slides": [{"section_role": "results", "title": "Fake 99.9% claim", "evidence_ids": [p_eids[0]], "bullets": ["Achieved 99.9% crosstalk."]}]},
        c2_tpl_prof, None, paper_prof2,
    )
    assert any("99.9%" in d for d in bad_diags), f"Expected unverified number rejection, got {bad_diags}"

    # Write valid compact edits.json for 6 slides
    compact_edits2 = {
        "reviewed_by_agent": True,
        "slides": [
            {"section_role": "cover", "title": "Sub-Millisecond Silicon Photonic Phase Arrays", "subtitle": "H. Zhou, R. Patel • CLEO | 7.5 min", "evidence_ids": p_by_role.get("overview", [p_eids[0]])[:1], "bullets": [], "speaker_notes": "Introduce dense 64-channel photonic beam-steering challenge."},
            {"section_role": "problem", "title": "Conventional Thermo-Optic Shifters Suffer 18.5% Thermal Crosstalk", "evidence_ids": p_by_role["problem"], "speaker_notes": "Explain why 92.0 µs thermal decay limits sub-millisecond reconfiguration."},
            {"section_role": "method", "title": "Deep-Trench Air-Clad Microheaters with 2.4 V Pre-Emphasis", "evidence_ids": p_by_role["method"] + [fig_ids["Figure 1"]], "bullets": ["Deep-trench air cladding driven by 2.4 V feedforward pulses locks phase within 6.4 µs (see Figure 1)."], "speaker_notes": "Trace Figure 1 step waveform showing overshoot-free 6.4 µs settling."},
            {"section_role": "results", "title": "Far-Field Steering Suppresses Side-Lobes to -24.6 dB Across 120 Runs", "evidence_ids": p_by_role["results"] + [fig_ids["Figure 10"]], "bullets": ["Across 120 calibration runs, crosstalk fell from 18.5% to 2.1% (p < 0.001) with -24.6 dB side-lobes (see Figure 10)."], "speaker_notes": "Point out Figure 10 side-lobe floor at -24.6 dB versus uncompensated grating lobes."},
            {"section_role": "results", "title": "Architecture Benchmark Confirms 14x Faster Switching Than Unclad TiN", "evidence_ids": [tbl_eid], "bullets": ["Deep-trench pulse architecture outperforms unclad TiN (92.0 µs) and shallow trench (34.0 µs) across all metrics (see Table 1)."], "speaker_notes": "Compare Table 1 columns across TiN baseline, prior shallow-trench work, and our 6.4 µs array."},
            {"section_role": "limitations", "title": "High-Temperature Headroom Boundary (85.0 °C) & Conclusions", "evidence_ids": p_by_role.get("limitations", []) + p_by_role.get("conclusion", []), "speaker_notes": "Disclose 14.0% voltage headroom drop above 85.0 °C and summarize verified gains."},
        ],
    }
    (w2 / "edits.json").write_text(json.dumps(compact_edits2, ensure_ascii=False, indent=2), encoding="utf-8")
    res2 = run_build(c2_json, w2, o2)
    el2 = round(time.perf_counter() - t0, 2)
    aud2 = json.loads((o2 / "conformance_report.json").read_text(encoding="utf-8"))
    out_plan2 = json.loads((o2 / "slide_plan.json").read_text(encoding="utf-8"))
    res_doc2 = json.loads((o2 / "result.json").read_text(encoding="utf-8"))
    assert out_plan2["total_allocated_seconds"] == 450, f"Expected exact 450s for 7.5 min, got {out_plan2['total_allocated_seconds']}"
    assert isinstance(res_doc2["case_id"], int) and res_doc2["case_id"] == 202602, "Integer case_id type altered!"
    assert len(res2["finalized_contract"]["schema_validation_errors"]) == 0

    # --- Scenario 3: Multi-Master Light/Dark Duplicate Layout Names, Sidebar Logo, Center Page #, Demo Scrub ---
    c3_json, c3_tpl, c3_titles, c3_fig, part_map3 = _setup_v3_case3_multimaster(work_root)
    c3_root = c3_json.parent.parent
    b3_pptx = _build_naive_baseline_pptx(c3_root / "base" / "naive.pptx", c3_titles, c3_fig)
    c3_tpl_prof = inspect_template_pptx(c3_tpl)
    b3_ren = render_pptx_to_pdf_and_pngs(b3_pptx, c3_root / "base" / "naive.pdf", c3_root / "base" / "previews", c3_tpl_prof)
    b3_aud = audit_adapted_presentation(b3_pptx, c3_tpl, None, b3_ren)

    t0 = time.perf_counter()
    w3, o3 = c3_root / "work", c3_root / "out"
    run_inspect(c3_json, w3, o3)
    # Explicitly select the DARK duplicate-named layout via `target_layout_partname` on Slide 2!
    (w3 / "edits.json").write_text(json.dumps({
        "reviewed_by_agent": True,
        "slide_edits": [
            {"source_slide_number": 2, "target_layout_partname": part_map3["dark_partname"]},
        ],
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    res3 = run_build(c3_json, w3, o3)
    el3 = round(time.perf_counter() - t0, 2)
    aud3 = json.loads((o3 / "conformance_report.json").read_text(encoding="utf-8"))
    man3 = json.loads((o3 / "adaptation_manifest.json").read_text(encoding="utf-8"))
    assert man3["slides"][1]["applied_layout_partname"] == part_map3["dark_partname"]
    assert man3["slides"][1]["effective_theme"]["is_dark_slide"] is True
    assert len(man3["removed_inherited_demo_shapes"]) >= 1

    # --- Scenario 4: Recoverability (Repeated inspect/build + overrides + fingerprint change preserving edits.json) & Hybrid Discrepancy ---
    c4_json, c4_tpl, c4_draft, c4_titles, c4_fig = _setup_v3_case4_recoverability_and_hybrid(work_root)
    c4_root = c4_json.parent.parent
    b4_pptx = _build_naive_baseline_pptx(c4_root / "base" / "naive.pptx", c4_titles, c4_fig)
    c4_tpl_prof = inspect_template_pptx(c4_tpl)
    b4_ren = render_pptx_to_pdf_and_pngs(b4_pptx, c4_root / "base" / "naive.pdf", c4_root / "base" / "previews", c4_tpl_prof)
    b4_aud = audit_adapted_presentation(b4_pptx, c4_tpl, None, b4_ren)

    t0 = time.perf_counter()
    w4, o4 = c4_root / "work", c4_root / "out"
    b_init4 = run_inspect(c4_json, w4, o4, template_override=c4_tpl, starting_deck_override=c4_draft)
    # Verify hybrid discrepancy caught draft's 84.0% vs paper's 91.5%!
    assert any(hd.get("draft_token") == "84.0%" for hd in b_init4["hybrid_discrepancies"]), f"Missed hybrid discrepancy: {b_init4['hybrid_discrepancies']}"
    assert len(b_init4["assets"]["unresolved_declared_paths"]) == 0, "Output path hint polluted unresolved_declared_paths!"

    # Author edits.json reconciling 84.0% -> verified 91.5%, then re-run inspect, build with explicit overrides, AND modify case.json fingerprint!
    (w4 / "edits.json").write_text(json.dumps({
        "reviewed_by_agent": True,
        "slide_edits": [
            {
                "source_slide_number": 2,
                "title": "循环稳定性经源论文核实达 91.5% 容量保持率",
                "bullets": ["500 次循环后容量保持率经源论文核实为 91.5%（修正初稿笔误，见 图 1）。"],
            }
        ],
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    # Repeat inspect AND repeat build with explicit flags AND touch case.json -> edits.json MUST survive all 3!
    run_inspect(c4_json, w4, o4, template_override=c4_tpl, starting_deck_override=c4_draft)
    run_build(c4_json, w4, o4, template_override=c4_tpl, starting_deck_override=c4_draft)
    c4_doc = json.loads(c4_json.read_text(encoding="utf-8"))
    c4_doc["notes"] = "Updated case metadata triggering bundle fingerprint refresh"
    c4_json.write_text(json.dumps(c4_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    res4 = run_build(c4_json, w4, o4)  # No-flag rebuild after fingerprint change: persisted role_overrides + edits.json both survive!
    el4 = round(time.perf_counter() - t0, 2)
    aud4 = json.loads((o4 / "conformance_report.json").read_text(encoding="utf-8"))
    re4 = Presentation(str(o4 / "presentation_adapted.pptx"))
    assert "91.5%" in re4.slides[1].shapes.title.text, "edits.json was lost across reinspect/rebuild!"

    adv_checks = _run_adversarial_unit_assertions(work_root, c1_tpl)

    for s_name, c_id, b_a, s_a, el_s, o_dir in [
        ("v3_case1_opc_xy_combo_group_richtext", "v3-case1-opc-migration", b1_aud, aud1, el1, o1),
        ("v3_case2_two_col_pdf_tables_compact_edits", "202602", b2_aud, aud2, el2, o2),
        ("v3_case3_multimaster_dark_light_sidebar_demo", "v3-case3-multimaster", b3_aud, aud3, el3, o3),
        ("v3_case4_recoverability_and_hybrid_audit", "v3-case4-recoverability", b4_aud, aud4, el4, o4),
    ]:
        total_base_gates += b_a["gates_passed"]
        total_skill_gates += s_a["gates_passed"]
        total_possible += s_a["gates_total"]
        results.append({
            "scenario": s_name,
            "case_id": c_id,
            "baseline_gates": f"{b_a['gates_passed']}/{b_a['gates_total']}",
            "skill_gates": f"{s_a['gates_passed']}/{s_a['gates_total']}",
            "skill_overall_passed": s_a["overall_passed"],
            "output_slide_count": s_a["slide_count"],
            "max_image_aspect_delta": s_a["gates"]["gate4_figure_aspect_ratio_and_citations"]["max_aspect_ratio_delta"],
            "within_layout_title_drift_pt": s_a["gates"]["gate5_full_deck_batch_consistency"]["within_layout_title_max_drift_pt"],
            "dropped_quant_tokens": len(s_a["gates"]["gate6_scientific_evidence_and_notes_fidelity"]["dropped_quantitative_tokens"]),
            "contact_sheet_png": s_a.get("contact_sheet_png"),
            "elapsed_sec": el_s,
        })

    summary = {
        "benchmark": "academic-ppt-template-adapter-v3-release-suite",
        "scenarios_tested": len(results),
        "baseline_total_gates_passed": f"{total_base_gates}/{total_possible}",
        "skill_total_gates_passed": f"{total_skill_gates}/{total_possible}",
        "adversarial_unit_checks": adv_checks,
        "all_adversarial_checks_passed": all(adv_checks.values()),
        "all_scenarios_passed": (total_skill_gates == total_possible) and all(adv_checks.values()),
        "skill_sum_elapsed_sec": round(sum(r["elapsed_sec"] for r in results), 2),
        "total_elapsed_sec": round(time.perf_counter() - t_all, 2),
        "scenarios": results,
    }
    (work_root / "self_benchmark_v3_report.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description="Run v3 4-scenario + adversarial release benchmark")
    ap.add_argument("--work-dir", type=Path, default=None)
    args = ap.parse_args()
    if args.work_dir:
        rep = run_benchmark(args.work_dir)
    else:
        with tempfile.TemporaryDirectory(prefix="ppt_skill_v3_bench_") as td:
            rep = run_benchmark(Path(td))
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if rep["all_scenarios_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
