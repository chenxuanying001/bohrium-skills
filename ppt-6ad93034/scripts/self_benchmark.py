#!/usr/bin/env python3
"""Comprehensive End-to-End & Codex v3 Forensic Release Benchmark for `academic-ppt-generator-editor` (v4.0).

Executes all binary fixture synthesis, pipeline runs, OPC rebinding, and adversarial checks strictly inside
`--work-dir` (outside the submission directory so the skill package remains 100% pure UTF-8 text):

- Scenario A (`fresh_template_build`): 3-action `prepare -> run -> finalize` fresh 6-slide build with custom template.
- Scenario B (`multi_round_surgical_edit_and_rollback`): `v0 -> v1 -> v2` surgical edits + `v0` (no evidence map) & `v1` rollback.
- Scenario C (`adversarial_science_matrix`): Swapped inequality, wrong variable, `%` vs `pp`, reversed delta operands,
  cross-sheet borrowed uncertainty, nonexistent locator, duplicate/wrong slide ID, figure-only headline link, and valid integer acceptance.
- Scenario D (`opc_rebind_and_surgical_identities`): Sparse slide IDs, delete max slide ID + insert monotonic ID,
  internal slide hyperlinks, sections & custom shows, native chart + embedded `.xlsx` workbook update, SmartArt OPC part,
  rotated cropped image inside nested group, merged table conflict rejection, `<a:br>` break-separated digits,
  `<a:fld>` field-only text, zero-match rejection, and extra notes graphic preserved through lossless OPC template rebinding.
- Scenario E (`contract_projection_and_revision_coherence`): Root `$ref`, closed nested artifact objects (`slide_evidence_map` object,
  `headline`/`points` slide aliases), `oneOf` exclusivity, `const: 1` vs `True`, explicit `False` vs missing nested boolean,
  `maxItems` idempotence on repeated `finalize`, 2 successive builds + failed 3rd schema projection keeping output coherent,
  pre-render editable checkpoint discovery (`skip_render=True`), invalid `case.json` & conflicting role declarations.
- Scenario F (`two_col_rotated_pdf_and_sparse_xlsx`): 2-column rotated PDF with multi-panel figures & vector table +
  multi-sheet sparse `.xlsx` with relationship-resolved sheet names, `inlineStr`, duplicate headers, A1 replot & uncached formula.
- Scenario G (`typed_slots_fit_and_render_resilience`): Left-picture/right-text, visual-only preserved picture slot,
  separate figure+table slots, inherited master footer, nonexistent `strict_layout`, oversized merged cell `fit_error`,
  layered callout card, hidden slide, broken declared renderer probe, rasterizer failure preserving valid PDF, and corrupt/duplicate/stale PNG detection.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lxml import etree  # type: ignore
from PIL import Image, ImageDraw  # type: ignore
from pptx import Presentation  # type: ignore
from pptx.chart.data import CategoryChartData  # type: ignore
from pptx.enum.chart import XL_CHART_TYPE  # type: ignore
from pptx.opc.package import Part  # type: ignore
from pptx.opc.packuri import PackURI  # type: ignore
from pptx.util import Inches, Pt  # type: ignore

from contract_guard import (
    atomic_write_json,
    finalize_result,
    init_checkpoint,
    inspect_case_contract,
    validate_against_schema,
)
from deck_auditor import audit_deck
from deck_builder import (
    create_default_academic_template,
    populate_slide_from_spec,
    select_slide_layout,
    verify_pptx_zip_integrity,
)
from deck_editor import apply_edit_plan
from figure_pipeline import crop_pdf_figure, replot_chart, run_figure_manifest
from ppt_pipeline import (
    run_build_workflow,
    run_edit_workflow,
    run_prepare_workflow,
    run_rollback_workflow,
    run_unified_workflow,
)
from render_preview import _rasterize_valid_native_pdf, render_deck_previews, resolve_render_binaries
from source_ingestor import ingest_bundle, inspect_pptx, load_tabular_dataset

NS_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
NS_P_URI = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
NS_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _create_synthetic_paper_and_csv(fixture_dir: Path) -> tuple[Path, Path, Path]:
    try:
        import pymupdf as fitz  # type: ignore
    except ImportError:
        import fitz  # type: ignore

    fixture_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = fixture_dir / "sparse_attention_paper.pdf"
    csv_path = fixture_dir / "benchmark_results.csv"
    ablation_csv = fixture_dir / "ablation_study.csv"

    csv_path.write_text(
        "Method,Top1_Accuracy,Acc_Err,Latency_ms,Latency_Err\n"
        "Dense-Transformer,88.6,0.4,4.02,0.12\n"
        "Linformer-64,87.9,0.5,2.15,0.08\n"
        "BlockSparse-Ours,91.4,0.3,1.42,0.05\n",
        encoding="utf-8",
    )
    ablation_csv.write_text(
        "Variant,Top1_Accuracy\n"
        "Full BlockSparse-Ours,91.4\n"
        "w/o Dynamic Routing,89.7\n"
        "w/o Local Window Prior,88.2\n"
        "Uniform Random Mask,85.1\n",
        encoding="utf-8",
    )

    doc = fitz.open()
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text(
        (50, 68),
        "Dynamic Block-Sparse Routing for Low-Latency Scientific Sequence Modeling\n\n"
        "1 Introduction\n"
        "Standard dense self-attention incurs quadratic memory and latency overhead on long sequences.\n"
        "Existing fixed-pattern sparse approximations lose 0.7% accuracy on fine-grained structural benchmarks.\n"
        "Across n = 128 long-sequence evaluation tasks (sequence length L = 4096), dense attention requires\n"
        "4.02 ± 0.12 ms per batch on an A100 GPU, bottlenecking real-time closed-loop inference.\n",
        fontsize=11,
    )

    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((50, 58), "2 Method and Routing Architecture", fontsize=13)
    shape = p2.new_shape()
    shape.draw_rect(fitz.Rect(75, 95, 215, 165))
    shape.finish(color=(0.06, 0.16, 0.26), fill=(0.91, 0.95, 0.99), width=1.5)
    shape.draw_rect(fitz.Rect(245, 95, 385, 165))
    shape.finish(color=(0.0, 0.45, 0.70), fill=(0.88, 0.96, 0.93), width=1.5)
    shape.draw_rect(fitz.Rect(415, 95, 535, 165))
    shape.finish(color=(0.83, 0.37, 0.0), fill=(0.99, 0.94, 0.89), width=1.5)
    shape.draw_line(fitz.Point(215, 130), fitz.Point(245, 130))
    shape.draw_line(fitz.Point(385, 130), fitz.Point(415, 130))
    shape.finish(color=(0.15, 0.20, 0.25), width=2.0)
    shape.commit()
    p2.insert_text((92, 133), "Token Chunks (B=64)", fontsize=10)
    p2.insert_text((258, 133), "Top-k Router (k=8)", fontsize=10)
    p2.insert_text((426, 133), "Fused Sparse Kernel", fontsize=10)
    p2.insert_text((75, 190), "Figure 1: Three-stage dynamic block-sparse routing pipeline with k = 8 active blocks.", fontsize=10)
    p2.insert_text(
        (50, 235),
        "2.1 Complexity Reduction\n"
        "Partitioning length L = 4096 into block size B = 64 yields 64 candidate blocks; selecting k = 8 blocks\n"
        "retains 12.5% active attention density alongside a 128-token local window prior (unrelated calibration 64.3%).\n",
        fontsize=11,
    )

    p3 = doc.new_page(width=595, height=842)
    p3.insert_text(
        (50, 65),
        "3 Experimental Results and Limitations\n"
        "Table 1 reports main accuracy and latency across n = 128 test tasks (paired t-test p < 0.001).\n"
        "BlockSparse-Ours achieves 91.4 ± 0.3% Top-1 accuracy (+2.8% over Dense-Transformer at 88.6 ± 0.4%)\n"
        "while cutting inference latency to 1.42 ± 0.05 ms (a 2.83x speedup vs 4.02 ± 0.12 ms; memory down 54.2%).\n\n"
        "3.2 Ablation Study\n"
        "Removing dynamic routing drops Top-1 accuracy to 89.7% (-1.7%), removing local window prior drops\n"
        "accuracy to 88.2% (-3.2%), and uniform random masking degrades accuracy to 85.1% (-6.3%).\n\n"
        "4 Limitations\n"
        "When sequence length L < 512, router dispatch overhead (0.18 ms) offsets sparse kernel savings;\n"
        "hardware profiling was restricted to FP16 on single-node A100 GPUs (80 GB).\n",
        fontsize=11,
    )
    doc.save(str(pdf_path))
    doc.close()
    return pdf_path, csv_path, ablation_csv


def _create_custom_master_template_with_demo_slide(tpl_path: Path) -> Path:
    prs = create_default_academic_template(language="zh")
    demo = prs.slides.add_slide(prs.slide_layouts[0])
    demo.shapes.title.text = "TEMPLATE DEMO SLIDE - MUST BE STRIPPED CLEANLY"
    prs.save(str(tpl_path))
    return tpl_path


def _make_sample_png(path: Path, color: tuple[int, int, int] = (20, 90, 160), label: str = "Panel") -> Path:
    im = Image.new("RGB", (320, 200), (245, 248, 252))
    d = ImageDraw.Draw(im)
    d.rectangle([12, 12, 308, 188], outline=color, width=5, fill=(230, 240, 250))
    d.rectangle([40, 60, 140, 160], fill=color)
    d.rectangle([170, 40, 270, 160], fill=(210, 95, 20))
    d.text((24, 22), label, fill=(15, 23, 42))
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, format="PNG")
    return path


def _test_opc_rebind_and_surgical_identities(work_root: Path, pdf_path: Path, csv_path: Path) -> dict[str, Any]:
    """Codex v3 P0.1 Release Test: sparse IDs, chart+workbook, SmartArt, nested rotated cropped image,
    merged table conflict, internal links, sections/customShow, notes graphic, break-separated digits & field-only text."""
    d_dir = work_root / "scenario_d_p0_1_opc_rebind"
    d_dir.mkdir(parents=True, exist_ok=True)

    img_a = _make_sample_png(d_dir / "panel_a.png", (0, 114, 178), "Original Group Crop")
    img_b = _make_sample_png(d_dir / "panel_b.png", (0, 158, 115), "Replaced Group Crop")
    notes_img = _make_sample_png(d_dir / "notes_diag.png", (180, 60, 40), "Notes Graphic")

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    # Create 4 slides and assign sparse slide IDs: [256, 271, 310, 405] (max ID = 405!)
    s1 = prs.slides.add_slide(prs.slide_layouts[1])
    s2 = prs.slides.add_slide(prs.slide_layouts[1])
    s3 = prs.slides.add_slide(prs.slide_layouts[1])
    s4 = prs.slides.add_slide(prs.slide_layouts[1])
    sparse_ids = [256, 271, 310, 405]
    for el, sid in zip(prs.slides._sldIdLst, sparse_ids):
        el.set("id", str(sid))

    # Slide 1 (id=256): Mixed runs (bold, superscript, external link, internal slide links to 310 & 405),
    # break-separated digits ("9" + <a:br/> + "1"), and field-only paragraph
    s1.shapes.title.text = "BlockSparse Routing: 91.4% Accuracy across n = 128 Tasks"
    body1_sid = s1.placeholders[1].shape_id
    tf1 = s1.placeholders[1].text_frame
    p_mix = tf1.paragraphs[0]
    r1 = p_mix.add_run()
    r1.text = "Draft metric: "
    r2 = p_mix.add_run()
    r2.text = "9"
    r2.font.bold = True
    r3 = p_mix.add_run()
    r3.text = "1%"
    r3.font.bold = True
    r_sup = p_mix.add_run()
    r_sup.text = "[1]"
    r_sup._r.get_or_add_rPr().set("baseline", "30000")
    r_ext = p_mix.add_run()
    r_ext.text = " (L = 4096)"
    r_ext.hyperlink.address = "https://example.org/blocksparse"

    # Break-separated digits `"9" + <a:br/> + "1"`: MUST NOT match `"91"`!
    p_brk = tf1.add_paragraph()
    rb1 = p_brk.add_run()
    rb1.text = "Stage count 9"
    etree.SubElement(p_brk._p, f"{NS_A}br")
    rb2 = p_brk.add_run()
    rb2.text = "1 stage index"

    # Field-only paragraph `<a:fld>`: MUST preserve `<a:fld>` node after field text replacement!
    p_fld = tf1.add_paragraph()
    fld_el = etree.SubElement(p_fld._p, f"{NS_A}fld", id="{11111111-2222-3333-4444-555555555555}", type="datetime1")
    etree.SubElement(fld_el, f"{NS_A}rPr", lang="en-US")
    fld_t = etree.SubElement(fld_el, f"{NS_A}t")
    fld_t.text = "Rev-91"

    # Internal slide hyperlinks on Slide 1 -> Slide 3 (310, survives) and Slide 4 (405, will be deleted!)
    link_box_ok = s1.shapes.add_textbox(Inches(0.8), Inches(5.8), Inches(3.5), Inches(0.5))
    r_lok = link_box_ok.text_frame.paragraphs[0].add_run()
    r_lok.text = "Jump to Results (310)"
    rid_to_s3 = s1.part.relate_to(s3.part, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide")
    etree.SubElement(r_lok._r.get_or_add_rPr(), f"{NS_A}hlinkClick", attrib={f"{NS_R}id": rid_to_s3, "action": "ppaction://hlinksldjump"})

    link_box_del = s1.shapes.add_textbox(Inches(4.6), Inches(5.8), Inches(3.5), Inches(0.5))
    r_ldel = link_box_del.text_frame.paragraphs[0].add_run()
    r_ldel.text = "Jump to Appendix (405)"
    rid_to_s4 = s1.part.relate_to(s4.part, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide")
    etree.SubElement(r_ldel._r.get_or_add_rPr(), f"{NS_A}hlinkClick", attrib={f"{NS_R}id": rid_to_s4, "action": "ppaction://hlinksldjump"})

    # Extra graphic on Slide 1 `notes_slide`
    s1.notes_slide.notes_text_frame.text = "Spoken intro referencing n = 128 benchmark tasks."
    _, notes_img_rid = s1.notes_slide.part.get_or_add_image_part(str(notes_img))
    s1.notes_slide.shapes._spTree.add_pic(
        s1.notes_slide.shapes._next_shape_id,
        "NotesExtraDiagram",
        "Notes Extra Diagram",
        notes_img_rid,
        Inches(0.6),
        Inches(5.0),
        Inches(2.0),
        Inches(1.25),
    )

    # Slide 2 (id=271): Nested 2-level group with rotated (`15 deg`) cropped image + SmartArt diagram OPC part + Merged table
    s2.shapes.title.text = "Dynamic Router Selects k = 8 of 64 Blocks (12.5% Density)"
    s2.placeholders[1].text_frame.text = "Retains 128-token local window prior at L = 4096."
    outer_grp = s2.shapes.add_group_shape()
    inner_grp = outer_grp.shapes.add_group_shape()
    g_pic = inner_grp.shapes.add_picture(str(img_a), Inches(0.8), Inches(2.5), width=Inches(3.2))
    g_pic.rotation = 15.0
    g_pic.crop_left = 0.10
    g_pic.crop_right = 0.10
    g_pic_sid = g_pic.shape_id

    # Attach synthetic SmartArt `diagrams/data1.xml` OPC part & graphicFrame to Slide 2
    smart_blob = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<dgm:dataModel xmlns:dgm="http://schemas.openxmlformats.org/drawingml/2006/diagram"><dgm:ptLst/></dgm:dataModel>'
    )
    smart_part = Part(
        PackURI("/ppt/diagrams/data1.xml"),
        "application/vnd.openxmlformats-officedocument.drawingml.diagramData+xml",
        prs.part.package,
        smart_blob,
    )
    smart_rid = s2.part.relate_to(smart_part, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/diagramData")
    gf_xml = etree.fromstring(
        f'<p:graphicFrame xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        f'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        f'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        f'xmlns:dgm="http://schemas.openxmlformats.org/drawingml/2006/diagram">'
        f'<p:nvGraphicFramePr><p:cNvPr id="99" name="SmartArt 1"/><p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr>'
        f'<p:xfrm><a:off x="4572000" y="2286000"/><a:ext cx="3200000" cy="1800000"/></p:xfrm>'
        f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/diagram">'
        f'<dgm:relIds r:dm="{smart_rid}"/></a:graphicData></a:graphic></p:graphicFrame>'
    )
    s2.shapes._spTree.append(gf_xml)

    # Merged table on Slide 2
    mt_shp = s2.shapes.add_table(2, 2, Inches(7.2), Inches(4.4), Inches(5.0), Inches(1.8))
    mt = mt_shp.table
    mt.cell(0, 0).text = "Config"
    mt.cell(0, 1).text = "Active Blocks"
    mt.cell(1, 0).merge(mt.cell(1, 1))
    mt.cell(1, 0).text = "Merged: k = 8 / 64 (12.5%)"
    s2.notes_slide.notes_text_frame.text = "Walk through the three-stage routing diagram and merged config summary."

    # Slide 3 (id=310): Native chart with embedded `.xlsx` workbook (initial rounded 91.0 -> to be updated to 91.4!)
    s3.shapes.title.text = "BlockSparse Reaches 91.4% Top-1 Accuracy at 1.42 ms Latency"
    s3.placeholders[1].text_frame.text = "Outperforms Dense-Transformer (88.6%, 4.02 ms) by +2.8% (p < 0.001)."
    c_data = CategoryChartData()
    c_data.categories = ["Dense-Transformer", "Linformer-64", "BlockSparse-Ours"]
    c_data.add_series("Top1_Accuracy", (88.6, 87.9, 91.0))
    ch_shp = s3.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(6.5), Inches(2.0), Inches(6.0), Inches(4.4), c_data)
    ch_sid = ch_shp.shape_id
    s3.notes_slide.notes_text_frame.text = "Highlight the +2.8% accuracy improvement and 2.83x speedup in the native chart."

    # Slide 4 (id=405, maximum slide_id!): obsolete appendix slide to be deleted
    s4.shapes.title.text = "Obsolete Scratch Appendix Slide"
    s4.placeholders[1].text_frame.text = "Temporary scratch notes to remove."

    # Add PowerPoint `<p14:sectionLst>` (Section A: 256, 271, 310; Section B: only 405 -> must be pruned when 405 is deleted!)
    # and `<p:custShowLst>` referencing s3 and s4
    s3_pres_rid = prs.slides._sldIdLst[2].rId
    s4_pres_rid = prs.slides._sldIdLst[3].rId
    ext_lst = etree.SubElement(prs._element, f"{NS_P_URI}extLst")
    ext_sec = etree.fromstring(
        '<p:ext xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'xmlns:p14="http://schemas.microsoft.com/office/powerpoint/2010/main" '
        'uri="{521415D9-36F7-43E2-AB2F-B90AF26B5E84}">'
        '<p14:sectionLst>'
        '<p14:section name="MainTalk" id="{A1111111-1111-1111-1111-111111111111}">'
        '<p14:sldIdLst><p14:sldId id="256"/><p14:sldId id="271"/><p14:sldId id="310"/></p14:sldIdLst>'
        '</p14:section>'
        '<p14:section name="ObsoleteAppendix" id="{B2222222-2222-2222-2222-222222222222}">'
        '<p14:sldIdLst><p14:sldId id="405"/></p14:sldIdLst>'
        '</p14:section>'
        '</p14:sectionLst></p:ext>'
    )
    ext_lst.append(ext_sec)
    cust_xml = etree.fromstring(
        f'<p:custShowLst xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        f'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<p:custShow name="ShortPitch" id="0"><p:sldLst><p:sld r:id="{s3_pres_rid}"/><p:sld r:id="{s4_pres_rid}"/></p:sldLst></p:custShow>'
        f'<p:custShow name="AppendixOnly" id="1"><p:sldLst><p:sld r:id="{s4_pres_rid}"/></p:sldLst></p:custShow>'
        f'</p:custShowLst>'
    )
    prs._element.append(cust_xml)

    rich_start_pptx = d_dir / "rich_starting_deck.pptx"
    prs.save(str(rich_start_pptx))

    # 1. Negative checks: zero-match `text_replacements` and conflicting writes to same merged cell MUST raise ValueError!
    zero_match_plan = d_dir / "zero_match_plan.json"
    atomic_write_json(
        zero_match_plan,
        {"operations": [{"op": "update_slide", "slide_id": 256, "text_replacements": {"NONEXISTENT_TOKEN": "X"}}]},
    )
    zero_match_rejected = False
    try:
        apply_edit_plan(rich_start_pptx, zero_match_plan, d_dir / "zm_out.pptx")
    except ValueError:
        zero_match_rejected = True
    assert zero_match_rejected, "Zero-match text_replacements must fail fast when allow_zero_matches is not set!"

    conflict_merge_plan = d_dir / "conflict_merged_cell_plan.json"
    atomic_write_json(
        conflict_merge_plan,
        {
            "operations": [
                {
                    "op": "update_slide",
                    "slide_id": 271,
                    "table_updates": [
                        {"row": 1, "col": 0, "value": "Write A"},
                        {"row": 1, "col": 1, "value": "Write B"},
                    ],
                }
            ]
        },
    )
    merged_conflict_rejected = False
    try:
        apply_edit_plan(rich_start_pptx, conflict_merge_plan, d_dir / "mc_out.pptx")
    except ValueError:
        merged_conflict_rejected = True
    assert merged_conflict_rejected, "Two writes resolving to the same merged cell origin must raise ValueError!"

    # 2. No-rebind surgical edit: update ONLY Slide 1 ("91%" -> "91.4%", "Rev-91" -> "Rev-91.4")
    #    Verify break-separated "9\n1" is UNCHANGED, `<a:fld>` survives, superscript & link survive, and Slides 2..4 are UNTOUCHED!
    no_rebind_plan = d_dir / "no_rebind_plan.json"
    atomic_write_json(
        no_rebind_plan,
        {
            "version_tag": "v1_norebind",
            "operations": [
                {
                    "op": "update_slide",
                    "slide_id": 256,
                    "target_shape_id": body1_sid,
                    "text_replacements": {"91": "91.4"},
                    "expected_match_counts": {"91": 2},
                    "rationale": "Fix cross-run 91% and field Rev-91 without matching break-separated 9<br/>1.",
                }
            ],
        },
    )
    nr_res = apply_edit_plan(rich_start_pptx, no_rebind_plan, d_dir / "norebind_out.pptx", diff_dir=d_dir / "nr_diff")
    assert nr_res["diff_summary"]["modified"] == 1 and nr_res["diff_summary"]["untouched"] == 3
    nr_prs = Presentation(str(d_dir / "norebind_out.pptx"))
    nr_s1_xml = nr_prs.slides[0]._element.xml
    assert "91.4%" in nr_prs.slides[0].placeholders[1].text_frame.paragraphs[0].text
    p1_brk_para = nr_prs.slides[0].placeholders[1].text_frame.paragraphs[1]
    assert p1_brk_para.text in {"Stage count 9\x0b1 stage index", "Stage count 9\n1 stage index"} and "91.4" not in p1_brk_para.text
    assert 'baseline="30000"' in nr_s1_xml, "Superscript baseline lost during single-pass replacement!"
    assert "<a:fld " in nr_s1_xml and "Rev-91.4" in nr_s1_xml, "Field <a:fld> node was erased or not updated in-place!"

    # 3. Full Rebind + Original-ID Edits + Chart/Workbook Sync + Group Picture Replace + Delete Max ID (405) + Insert + Reorder
    distinct_tpl = _create_custom_master_template_with_demo_slide(d_dir / "distinct_target_template.pptx")
    rebind_plan = d_dir / "full_opc_rebind_plan.json"
    atomic_write_json(
        rebind_plan,
        {
            "version_tag": "v1_opc_rebound",
            "target_slide_count": 4,
            "summary_rationale": "Edit by original IDs, sync native chart+workbook, replace nested rotated cropped group picture, delete max ID 405, insert boundary slide > 405, reorder, and losslessly OPC-rebind onto distinct template.",
            "operations": [
                {
                    "op": "update_slide",
                    "slide_id": 256,
                    "target_shape_id": body1_sid,
                    "text_replacements": {"91": "91.4"},
                    "expected_match_counts": {"91": 2},
                    "evidence": [{"claim_id": "C1", "source_file": pdf_path.name, "locator": "p1"}],
                    "rationale": "Update cross-run 91% and field Rev-91 on Slide 256.",
                },
                {
                    "op": "replace_figure",
                    "slide_id": 271,
                    "target_shape_id": g_pic_sid,
                    "figure": {"figure_id": "grp_rep", "image_path": str(img_b)},
                    "evidence": [{"claim_id": "C2", "source_file": pdf_path.name, "locator": "p2"}],
                    "rationale": "Replace rotated cropped image inside nested group preserving transform, crop, and 15-deg rotation.",
                },
                {
                    "op": "update_chart_data",
                    "slide_id": 310,
                    "target_shape_id": ch_sid,
                    "series": "Top1_Accuracy",
                    "category": "BlockSparse-Ours",
                    "expected_old_value": 91.0,
                    "new_value": 91.4,
                    "evidence": [{"claim_id": "C3", "source_file": csv_path.name, "locator": "A1:E4"}],
                    "rationale": "Sync native chart XML cache and embedded .xlsx workbook from 91.0 to 91.4.",
                },
                {
                    "op": "delete_slide",
                    "slide_id": 405,
                    "rationale": "Delete maximum slide ID 405 to test monotonic high-water allocator and section/hyperlink cleanup.",
                },
                {
                    "op": "insert_slide",
                    "position": 4,
                    "slide_alias": "inserted_limitations",
                    "slide": {
                        "narrative_role": "limitations_and_conclusion",
                        "layout": "Title and Content",
                        "title": "Boundary Condition: Router Overhead (0.18 ms) Dominates Below L = 512",
                        "bullets": ["**Deployment threshold**: Fall back to dense kernel when **L < 512** on A100 (**80 GB**)"],
                        "speaker_notes": "Close with the explicit sequence-length boundary condition.",
                        "evidence": [{"claim_id": "C4", "source_file": pdf_path.name, "locator": "p3"}],
                    },
                    "rationale": "Insert verified limitation slide with monotonic ID strictly > 405.",
                },
                {
                    "op": "reorder_slides",
                    "new_order_slide_ids": [256, 310, 271, "inserted_limitations"],
                    "rationale": "Lead with headline chart (310) before architecture (271).",
                },
            ],
        },
    )

    reb_out_pptx = d_dir / "rebound_final.pptx"
    reb_res = apply_edit_plan(
        input_pptx=rich_start_pptx,
        plan_path=rebind_plan,
        output_pptx=reb_out_pptx,
        diff_dir=d_dir / "reb_diff",
        template_pptx=distinct_tpl,
    )
    assert reb_res["status"] == "edited", f"Expected clean edited status, got: {reb_res}"
    assert reb_res["target_template_conformance"]["masters_xml_matched"] is True
    assert reb_res["target_template_conformance"]["themes_matched"] is True
    assert reb_res["target_template_conformance"]["layouts_matched"] is True

    # Inspect reopened rebound deck thoroughly!
    reb_info = inspect_pptx(reb_out_pptx)
    sids_after = [s["slide_id"] for s in reb_info["slides"]]
    assert sids_after[:3] == [256, 310, 271], f"Expected reordered original IDs [256, 310, 271], got {sids_after}"
    assert sids_after[3] > 405, f"Inserted slide ID {sids_after[3]} reused or fell below deleted max ID 405!"

    # Diff must report 1 removed (405) and 1 added (>405), NEVER conflating them into modified!
    diff_doc = json.loads(Path(reb_res["diff_report_json"]).read_text(encoding="utf-8"))
    assert [r["slide_id"] for r in diff_doc["slides_removed"]] == [405]
    assert [a["slide_id"] for a in diff_doc["slides_added"]] == [sids_after[3]]

    # Slide 1 (now pos 1, id=256): internal hyperlink to 310 intact, broken link to deleted 405 pruned, notes graphic intact!
    s_256 = reb_info["slides"][0]
    assert s_256["internal_slide_links"] == [310], f"Expected surviving internal link [310], got {s_256['internal_slide_links']}"
    assert s_256["notes_extra_graphics_count"] == 1, "Extra graphic on notes_slide was lost during OPC rebind!"
    assert "n = 128" in s_256["speaker_notes"]

    # Slide 2 in presentation order is id=310: native chart cache == 91.4 AND embedded `.xlsx` workbook == 91.4!
    s_310 = reb_info["slides"][1]
    assert len(s_310["charts"]) == 1
    assert s_310["charts"][0]["series"][0]["values"] == [88.6, 87.9, 91.4], f"Chart cache mismatch: {s_310['charts']}"
    reopened_prs = Presentation(str(reb_out_pptx))
    ch_part = next(s for s in reopened_prs.slides[1].shapes if getattr(s, "has_chart", False)).chart.part
    import openpyxl  # type: ignore

    wb_emb = openpyxl.load_workbook(io.BytesIO(ch_part.chart_workbook.xlsx_part.blob), data_only=True)
    assert abs(float(wb_emb.active["B4"].value) - 91.4) < 1e-6, f"Embedded chart workbook B4={wb_emb.active['B4'].value} != 91.4!"

    # Slide 3 in presentation order is id=271: SmartArt part preserved, merged table topology preserved, nested group picture rotated & cropped!
    s_271 = reb_info["slides"][2]
    assert len(s_271["smartart_parts"]) == 1, f"SmartArt part lost on OPC rebind: {s_271}"
    assert len(s_271["table_structures"][0]["merge_spans"]) == 1, "Merged table topology lost on OPC rebind!"
    assert len(s_271["images"]) == 1
    assert abs(s_271["images"][0]["rotation_deg"] - 15.0) < 0.1, f"Nested group image rotation lost: {s_271['images'][0]}"
    assert s_271["images"][0]["crop"][0] == 0.1 and s_271["images"][0]["sha256"] == _sha256(img_b)

    # Empty section ("ObsoleteAppendix") and empty custom show ("AppendixOnly") pruned, surviving section reordered to [256, 310, 271]!
    pres_xml = reopened_prs._element.xml
    assert "ObsoleteAppendix" not in pres_xml, "Empty section container was not pruned!"
    assert "AppendixOnly" not in pres_xml, "Empty customShow container was not pruned!"
    assert "MainTalk" in pres_xml and "ShortPitch" in pres_xml

    return {
        "opc_rebind_target_conformance": True,
        "monotonic_inserted_slide_id": sids_after[3],
        "chart_cache_and_workbook_91_4_verified": True,
        "smartart_nested_group_crop_rotation_notes_graphic_preserved": True,
        "break_boundary_and_fld_preserved": True,
        "empty_sections_and_dead_hyperlinks_pruned": True,
    }


def _test_contract_projection_and_revision_coherence(work_root: Path, pdf_path: Path, csv_path: Path) -> dict[str, Any]:
    """Codex v3 P0.2 Release Test: root `$ref`, closed nested objects, `oneOf` exclusivity, `const: 1` vs `True`,
    explicit `False` vs missing nested bool, bounded `change_records` finalized twice, 2 successive builds + failed 3rd projection,
    `skip_render` editable checkpoint, rollback through unmapped `v0`, and invalid/conflicting case detection."""
    e_dir = work_root / "scenario_e_p0_2_contracts"
    e_dir.mkdir(parents=True, exist_ok=True)

    # 1. Unit checks on validator: `oneOf` exclusivity & `const: 1` vs `True` & unresolved `$ref`
    oneof_schema = {"oneOf": [{"type": "number", "minimum": 0}, {"type": "integer", "maximum": 10}]}
    assert len(validate_against_schema(5, oneof_schema)) == 1, "5 matches BOTH oneOf branches and MUST be rejected!"
    assert len(validate_against_schema(5.5, oneof_schema)) == 0, "5.5 matches exactly 1 branch and MUST pass!"
    assert len(validate_against_schema(True, {"const": 1})) == 1, "Boolean True MUST NOT match const: 1!"
    assert len(validate_against_schema(True, {"enum": [0, 1]})) == 1, "Boolean True MUST NOT match enum: [0, 1]!"
    assert len(validate_against_schema({}, {"$ref": "#/$defs/DoesNotExist"})) == 1, "Unresolved $ref MUST fail explicitly!"

    # 2. Invalid `case.json` and conflicting role declarations visibility
    bad_case = e_dir / "invalid_case.json"
    bad_case.write_text("{ broken json ", encoding="utf-8")
    prep_bad = run_prepare_workflow(bad_case, e_dir / "bad_out", e_dir / "bad_work")
    assert prep_bad["status"] == "error" and any("case_parse_error" in b for b in prep_bad["blockers"])

    conf_dir = e_dir / "conflict_case_dir"
    conf_dir.mkdir(parents=True, exist_ok=True)
    p_same = create_default_academic_template(conf_dir / "shared.pptx")
    assert p_same is not None
    conf_case = conf_dir / "case.json"
    atomic_write_json(
        conf_case,
        {"case_id": "conf-01", "starting_deck_pptx": "shared.pptx", "template_pptx": "shared.pptx"},
    )
    prep_conf = run_prepare_workflow(conf_case, e_dir / "conf_out", e_dir / "conf_work")
    assert prep_conf["status"] == "error" and prep_conf["blockers"], "Conflicting same-file template/starting_deck must block!"

    # 3. Root `$ref`, closed `slide_evidence_map` object, `headline`/`points` slide item aliases, `const: 1`,
    #    missing nested boolean `human_verified` -> resolved with explicit `False`, and `change_records` (`maxItems: 2`) finalized TWICE!
    complex_contract = {
        "$ref": "#/$defs/HarborSubmission",
        "$defs": {
            "SlideItem": {
                "type": "object",
                "additionalProperties": False,
                "required": ["index", "headline", "points"],
                "properties": {
                    "index": {"type": "integer", "minimum": 1},
                    "headline": {"type": "string", "minLength": 3},
                    "points": {"type": "array", "items": {"type": "string"}},
                },
            },
            "HarborSubmission": {
                "type": "object",
                "additionalProperties": False,
                "required": ["case_id", "schema_ver", "status", "editable_pptx", "slide_evidence_map", "slides", "review_gate", "change_records"],
                "properties": {
                    "case_id": {"type": "string"},
                    "schema_ver": {"const": 1},
                    "status": {"type": "string", "enum": ["success", "partial", "failed"]},
                    "editable_pptx": {"type": "string", "minLength": 5},
                    "slide_evidence_map": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["path", "sha256", "coverage_ratio"],
                        "properties": {
                            "path": {"type": "string", "minLength": 5},
                            "sha256": {"type": "string", "minLength": 32},
                            "coverage_ratio": {"type": "number", "minimum": 0},
                        },
                    },
                    "slides": {"type": "array", "minItems": 2, "items": {"$ref": "#/$defs/SlideItem"}},
                    "review_gate": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["human_override_used"],
                        "properties": {"human_override_used": {"type": "boolean"}},
                    },
                    "change_records": {"type": "array", "maxItems": 2, "items": {"type": "object"}},
                },
            },
        },
    }

    c_dir = e_dir / "complex_input"
    c_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(pdf_path, c_dir / pdf_path.name)
    shutil.copy2(csv_path, c_dir / csv_path.name)
    c_case = c_dir / "case.json"
    atomic_write_json(c_case, {"case_id": "complex-ref-case", "output_contract": complex_contract})

    c_work = e_dir / "complex_work"
    c_out = e_dir / "complex_out"
    c_res_path = c_out / "result.json"

    prep_ok = run_prepare_workflow(c_case, c_out, c_work, c_res_path)
    assert prep_ok["status"] == "prepared", f"Prepare failed: {prep_ok}"

    def _make_mini_spec(n_slides: int, prefix: str) -> dict[str, Any]:
        slides = [
            {
                "slide_number": 1,
                "narrative_role": "title",
                "title": f"{prefix}: Dynamic Block-Sparse Routing (L = 4096)",
                "bullets": [" Reaches **91.4%** accuracy across **n = 128** tasks"],
                "speaking_seconds": 60,
                "speaker_notes": "Opening title framing the long-sequence benchmark setting.",
                "evidence": [
                    {"source_file": pdf_path.name, "locator": "p1"},
                    {"source_file": pdf_path.name, "locator": "p3"},
                ],
            }
        ]
        for idx in range(2, n_slides + 1):
            slides.append({
                "slide_number": idx,
                "narrative_role": "key_results" if idx < n_slides else "limitations_and_conclusion",
                "title": f"{prefix} Claim {idx}: 91.4% Top-1 Accuracy at 1.42 ms Latency (2.83x Speedup)",
                "bullets": ["Achieves **91.4 ± 0.3%** vs **88.6 ± 0.4%** (**p < 0.001**) at **1.42 ± 0.05 ms**"],
                "speaking_seconds": 60,
                "speaker_notes": f"Oral commentary for slide {idx} explaining benchmark latency and boundary conditions.",
                "evidence": [{"source_file": pdf_path.name, "locator": "p3"}],
            })
        return {
            "meta": {"audience": "conference_talk", "duration_minutes": float(n_slides), "target_slide_count": n_slides, "language": "en"},
            "slides": slides,
        }

    # Test pre-render editable checkpoint discovery (`skip_render=True`)
    spec_3 = e_dir / "author_3slides.json"
    atomic_write_json(spec_3, _make_mini_spec(3, "FirstBuild3"))
    ckpt_only = run_unified_workflow(spec_3, c_out, case_json=c_case, result_json=c_res_path, work_dir_override=c_work, skip_render=True)
    assert Path(ckpt_only["editable_checkpoint_pptx"]).is_file()
    assert (c_work / "run_manifest.json").is_file()

    # Run 1: 3-slide build -> `$/review_gate/human_override_used` is NOT yet supplied, so it MUST be flagged unresolved (`status == "partial"`)!
    r1 = run_unified_workflow(spec_3, c_out, case_json=c_case, result_json=c_res_path, work_dir_override=c_work)
    assert "$/review_gate/human_override_used" in r1["unresolved_required_fields"], (
        f"Synthetic default False was wrongly accepted as authoritative! {r1}"
    )
    assert r1["published_result_status"] == "partial"

    # Attempt a malicious patch trying to force `"status": "success"` WITHOUT answering `human_override_used` -> MUST remain `"partial"`!
    bad_status_patch = e_dir / "force_success.json"
    atomic_write_json(bad_status_patch, {"status": "success"})
    fin_blocked = finalize_result(c_case, c_res_path, patch_path=bad_status_patch, output_root=c_out)
    assert fin_blocked["published_status"] == "partial", "Status patch must NEVER override active unresolved blockers!"

    # Supply explicit authoritative `False` for `review_gate.human_override_used` (WITHOUT a status patch!) -> MUST auto-upgrade to `"success"`!
    good_bool_patch = e_dir / "explicit_false_patch.json"
    atomic_write_json(good_bool_patch, {"review_gate": {"human_override_used": False}})
    fin_1 = finalize_result(c_case, c_res_path, patch_path=good_bool_patch, output_root=c_out)
    fin_2 = finalize_result(c_case, c_res_path, output_root=c_out)
    assert fin_1["status"] == "finalized" and fin_1["published_status"] == "success"
    assert fin_2["status"] == "finalized" and fin_2["published_status"] == "success"
    disk_r1 = json.loads(c_res_path.read_text(encoding="utf-8"))
    assert validate_against_schema(disk_r1, complex_contract, complex_contract) == []
    assert disk_r1["review_gate"]["human_override_used"] is False
    assert len(disk_r1["change_records"]) <= 2, f"Repeated finalize violated maxItems=2: {disk_r1['change_records']}"
    assert len(disk_r1["slides"]) == 3 and disk_r1["slides"][0]["headline"].startswith("FirstBuild3")

    # Run 2: Successive build with DIFFERENT slide count (2 slides) and new headings -> MUST overwrite Run 1's 3-slide `slides`!
    spec_2 = e_dir / "author_2slides.json"
    atomic_write_json(spec_2, _make_mini_spec(2, "SecondBuild2"))
    r2 = run_unified_workflow(spec_2, c_out, case_json=c_case, result_json=c_res_path, work_dir_override=c_work)
    fin_r2 = finalize_result(c_case, c_res_path, patch_path=good_bool_patch, output_root=c_out)
    assert fin_r2["published_status"] == "success"
    disk_r2 = json.loads(c_res_path.read_text(encoding="utf-8"))
    assert len(disk_r2["slides"]) == 2 and disk_r2["slides"][0]["headline"].startswith("SecondBuild2"), (
        f"Stale slides from Run 1 survived into Run 2: {disk_r2['slides']}"
    )
    r2_pptx_sha = _sha256(c_out / "presentation.pptx")

    # Run 3: Deliberately fail schema validation (`slides` requires `minItems: 2`, build a 1-slide deck!)
    # Assert `c_out/presentation.pptx` AND `c_out/result.json` remain coherent on Run 2's 2-slide deck!
    spec_1_fail = e_dir / "author_1slide_schema_fail.json"
    atomic_write_json(spec_1_fail, _make_mini_spec(1, "Broken1Slide"))
    r3 = run_unified_workflow(spec_1_fail, c_out, case_json=c_case, result_json=c_res_path, work_dir_override=c_work)
    assert r3["promoted_to_output"] is False and len(r3["schema_errors"]) > 0
    assert _sha256(c_out / "presentation.pptx") == r2_pptx_sha, "Schema-failing Run 3 overwrote coherent Run 2 PPTX!"
    disk_after_r3 = json.loads(c_res_path.read_text(encoding="utf-8"))
    assert len(disk_after_r3["slides"]) == 2 and disk_after_r3["slides"][0]["headline"].startswith("SecondBuild2")

    # 4. Rollback through a `v0` WITHOUT an evidence map and a rendered `v1` WITH an evidence map
    rb_dir = e_dir / "rollback_v0_no_ev"
    rb_dir.mkdir(parents=True, exist_ok=True)
    # Copy clean 2-slide PPTX into an isolated input folder WITHOUT `slide_evidence_map.json`
    bare_v0_pptx = rb_dir / "input_only" / "bare_v0.pptx"
    bare_v0_pptx.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(c_out / "presentation.pptx", bare_v0_pptx)

    rb_case = rb_dir / "case.json"
    atomic_write_json(rb_case, {"case_id": "rb-v0-case", "starting_deck_pptx": str(bare_v0_pptx)})
    rb_out = rb_dir / "out"
    rb_work = rb_dir / "work"
    rb_res_json = rb_out / "result.json"
    run_prepare_workflow(rb_case, rb_out, rb_work, rb_res_json)

    v1_edit_plan = rb_dir / "v1_plan.json"
    atomic_write_json(
        v1_edit_plan,
        {
            "version_tag": "v1",
            "slide_evidence_updates": [
                {"slide_number": 1, "evidence_links": [{"source_file": bare_v0_pptx.name, "locator": "slide_id=256"}]},
                {"slide_number": 2, "evidence_links": [{"source_file": bare_v0_pptx.name, "locator": "slide_id=257"}]},
            ],
            "operations": [
                {
                    "op": "update_slide",
                    "slide_number": 2,
                    "title": "Updated V1 Headline: 91.4% Top-1 Accuracy at 1.42 ms",
                    "evidence": [{"source_file": bare_v0_pptx.name, "locator": "slide_id=257"}],
                    "rationale": "Create v1 with evidence map and diff report.",
                }
            ],
        },
    )
    ev1 = run_unified_workflow(v1_edit_plan, rb_out, case_json=rb_case, result_json=rb_res_json, work_dir_override=rb_work)
    assert ev1["status"] == "success" and (rb_out / "slide_evidence_map.json").is_file() and (rb_out / "slide_diff_report.json").is_file()

    # Roll back to `v0` (which had NO evidence map and NO diff report!)
    rb_to_v0 = run_rollback_workflow(
        rb_out / "version_ledger.json", "v0", rb_out / "presentation.pptx", case_json=rb_case, result_json=rb_res_json, work_dir_override=rb_work
    )
    assert not (rb_out / "slide_evidence_map.json").exists(), "Stale v1 slide_evidence_map.json survived rollback to unmapped v0!"
    assert not (rb_out / "slide_diff_report.json").exists(), "Stale v1 slide_diff_report.json survived rollback to v0!"
    assert json.loads(rb_res_json.read_text(encoding="utf-8"))["status"] == "partial", "Unmapped v0 rollback must not retain stale success!"

    # Roll forward back to `v1`: evidence map, diff report, and `success` status MUST all be restored!
    rb_to_v1 = run_rollback_workflow(
        rb_out / "version_ledger.json", "v1", rb_out / "presentation.pptx", case_json=rb_case, result_json=rb_res_json, work_dir_override=rb_work
    )
    assert rb_to_v0["stale_evidence_removed"] is True and rb_to_v1["evidence_map_restored"] is True
    assert (rb_out / "slide_evidence_map.json").is_file() and (rb_out / "slide_diff_report.json").is_file()
    assert json.loads(rb_res_json.read_text(encoding="utf-8"))["status"] == "success"

    return {
        "root_ref_closed_nested_oneof_const_bool_verified": True,
        "explicit_false_vs_synthetic_default_bool_verified": True,
        "idempotent_double_finalize_maxitems_verified": True,
        "coherent_revision_staging_on_schema_failure_verified": True,
        "rollback_v0_without_evidence_map_cleans_stale_state": True,
    }


def _test_two_col_rotated_pdf_sparse_xlsx_and_science_gates(work_root: Path, pdf_path: Path, csv_path: Path) -> dict[str, Any]:
    """Codex v3 P0.3 Release Test: 2-column rotated PDF with adjacent multi-panel figures & vector table +
    sparse multi-sheet XLSX with inlineStr, duplicate headers, A1 replot, uncached formula & strict science rejections."""
    try:
        import pymupdf as fitz  # type: ignore
    except ImportError:
        import fitz  # type: ignore

    f_dir = work_root / "scenario_f_p0_3_sources_and_science"
    f_dir.mkdir(parents=True, exist_ok=True)

    # 1. Construct 2-column PDF with:
    #    - Page 1: two adjacent multi-panel figures (Left col: Fig. 1 with panels (a) & (b); Right col: Fig. 2 with panels (a) & (b)) + 2-column prose
    #    - Page 2: Vector ruled table (`find_tables`) + rotated page (`rotation=90`) on Page 3 with caption!
    twocol_pdf = f_dir / "twocol_multipanel.pdf"
    doc = fitz.open()
    pg1 = doc.new_page(width=612, height=792)
    # Left column multi-panel Figure 1: x in [45..285]
    s_p1 = pg1.new_shape()
    s_p1.draw_rect(fitz.Rect(50, 70, 155, 160))
    s_p1.finish(color=(0, 0.3, 0.7), fill=(0.9, 0.95, 1.0), width=1.5)
    s_p1.draw_rect(fitz.Rect(170, 70, 280, 160))
    s_p1.finish(color=(0, 0.5, 0.4), fill=(0.9, 1.0, 0.95), width=1.5)
    # Right column multi-panel Figure 2: x in [325..565]
    s_p1.draw_rect(fitz.Rect(330, 70, 435, 160))
    s_p1.finish(color=(0.8, 0.3, 0.0), fill=(1.0, 0.94, 0.9), width=1.5)
    s_p1.draw_rect(fitz.Rect(450, 70, 560, 160))
    s_p1.finish(color=(0.6, 0.1, 0.4), fill=(0.98, 0.9, 0.96), width=1.5)
    s_p1.commit()
    pg1.insert_text((95, 173), "(a) Encoder", fontsize=9)
    pg1.insert_text((210, 173), "(b) Router", fontsize=9)
    pg1.insert_text((50, 192), "Figure 1: Left-column dual-panel architecture.", fontsize=9.5)

    pg1.insert_text((370, 173), "(a) Dense", fontsize=9)
    pg1.insert_text((490, 173), "(b) Sparse", fontsize=9)
    pg1.insert_text((330, 192), "Figure 2: Right-column latency breakdown.", fontsize=9.5)

    pg1.insert_textbox(fitz.Rect(50, 230, 285, 420), "Left Column Section\nAlpha metric reaches 94.2% under n = 64 samples (p < 0.01).", fontsize=10)
    pg1.insert_textbox(fitz.Rect(330, 230, 565, 420), "Right Column Section\nBeta metric reaches 77.5% under k = 64 clusters.", fontsize=10)

    # Page 2: Vector ruled table
    pg2 = doc.new_page(width=612, height=792)
    pg2.insert_text((50, 55), "Table 1: Vector Ruled Evaluation Matrix", fontsize=11)
    s_p2 = pg2.new_shape()
    rows_y = [75, 105, 135, 165]
    cols_x = [50, 210, 350, 490]
    for y in rows_y:
        s_p2.draw_line(fitz.Point(cols_x[0], y), fitz.Point(cols_x[-1], y))
    for x in cols_x:
        s_p2.draw_line(fitz.Point(x, rows_y[0]), fitz.Point(x, rows_y[-1]))
    s_p2.finish(color=(0.1, 0.1, 0.1), width=1.0)
    s_p2.commit()
    tbl_entries = [
        ["Model", "Accuracy (%)", "Latency (ms)"],
        ["Baseline-X", "83.1", "5.40"],
        ["Router-Y", "90.8", "1.95"],
    ]
    for ri, rvals in enumerate(tbl_entries):
        for ci, cval in enumerate(rvals):
            pg2.insert_text((cols_x[ci] + 10, rows_y[ri] + 20), cval, fontsize=10)

    # Page 3: Rotated page (90 degrees) with a figure & caption
    pg3 = doc.new_page(width=612, height=792)
    s_p3 = pg3.new_shape()
    s_p3.draw_rect(fitz.Rect(90, 100, 320, 220))
    s_p3.finish(color=(0.1, 0.4, 0.6), fill=(0.9, 0.96, 1.0), width=2.0)
    s_p3.commit()
    pg3.insert_text((90, 245), "Figure 3: Rotated page scaling curve.", fontsize=10)
    pg3.set_rotation(90)
    doc.save(str(twocol_pdf))
    doc.close()

    # Ingest 2-column rotated PDF and verify reading order, PDF table extraction, and multi-panel non-bleeding crop!
    pdf_bundle = ingest_bundle([twocol_pdf], f_dir / "twocol_bundle.json")
    doc_rec = pdf_bundle["documents"][0]
    p1_blocks_txt = [b["text"] for b in doc_rec["pages"][0]["blocks"]]
    left_sec_i = next(i for i, t in enumerate(p1_blocks_txt) if "Left Column Section" in t)
    right_sec_i = next(i for i, t in enumerate(p1_blocks_txt) if "Right Column Section" in t)
    assert left_sec_i < right_sec_i, f"2-column reading order interleaved columns: {p1_blocks_txt}"
    assert len(doc_rec.get("pdf_tables", [])) >= 1, "Vector ruled table on Page 2 was not extracted by parse_pdf_source!"

    crop1 = crop_pdf_figure(
        {"pdf_path": str(twocol_pdf), "page": 1, "caption_anchor": "Figure 1"},
        f_dir / "fig1_crop.png",
    )
    # Left column spans x ~ [50..280]: bbox must capture BOTH panels (width > 200pt) AND stay strictly in left column (x1 < 315)!
    assert crop1["crop_verified"] is True and crop1["included_panel_count"] >= 2, f"Multi-panel crop missed panel: {crop1}"
    assert (crop1["bbox_pt"][2] - crop1["bbox_pt"][0]) >= 210.0 and crop1["bbox_pt"][2] < 318.0, (
        f"Left-column Fig 1 crop bled into right column or missed a panel: {crop1['bbox_pt']}"
    )
    crop3_rot = crop_pdf_figure(
        {"pdf_path": str(twocol_pdf), "page": 3, "caption_anchor": "Figure 3"},
        f_dir / "fig3_rot_crop.png",
    )
    assert crop3_rot["page_rotation_deg"] == 90 and Path(crop3_rot["crop_context_png"]).is_file()

    # 2. Construct sparse multi-sheet `.xlsx` via raw OOXML ZIP (testing relationship-resolved custom sheet names,
    #    shared row label `"BlockSparse-Ours"`, sparse `c/@r`, duplicate headers, `inlineStr`, and uncached formula!)
    sparse_xlsx = f_dir / "sparse_multisheet.xlsx"
    with zipfile.ZipFile(sparse_xlsx, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet_custom_a.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/worksheets/sheet_custom_b.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets>'
            '<sheet name="MainBench" sheetId="1" r:id="rId10"/>'
            '<sheet name="CrossDomain" sheetId="2" r:id="rId20"/>'
            "</sheets></workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId10" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet_custom_a.xml"/>'
            '<Relationship Id="rId20" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet_custom_b.xml"/>'
            "</Relationships>",
        )
        # Sheet 1 (`MainBench`): duplicate header `Score`, `Score` + `Score_SD`; sparse row 5 skipping col B!
        zf.writestr(
            "xl/worksheets/sheet_custom_a.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1">'
            '<c r="A1" t="inlineStr"><is><t>Model</t></is></c>'
            '<c r="B1" t="inlineStr"><is><t>Score</t></is></c>'
            '<c r="C1" t="inlineStr"><is><t>Score_SD</t></is></c>'
            '<c r="D1" t="inlineStr"><is><t>Score</t></is></c>'
            "</row>"
            '<row r="2">'
            '<c r="A2" t="inlineStr"><is><t>Dense-Transformer</t></is></c>'
            '<c r="B2"><v>88.6</v></c><c r="C2"><v>0.4</v></c><c r="D2"><v>81.0</v></c>'
            "</row>"
            '<row r="4">'
            '<c r="A4" t="inlineStr"><is><t>BlockSparse-Ours</t></is></c>'
            '<c r="B4"><v>91.4</v></c><c r="C4"><v>0.3</v></c><c r="D4"><v>85.2</v></c>'
            "</row>"
            '<row r="6">'
            '<c r="A6" t="inlineStr"><is><t>SparseRowOnlyD</t></is></c>'
            '<c r="D6"><v>79.5</v></c>'
            "</row>"
            "</sheetData></worksheet>",
        )
        # Sheet 2 (`CrossDomain`): shares row label `BlockSparse-Ours` with DIFFERENT error `0.99` + uncached formula in C5!
        zf.writestr(
            "xl/worksheets/sheet_custom_b.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1">'
            '<c r="A1" t="inlineStr"><is><t>Model</t></is></c>'
            '<c r="B1" t="inlineStr"><is><t>Score</t></is></c>'
            '<c r="C1" t="inlineStr"><is><t>Score_SD</t></is></c>'
            "</row>"
            '<row r="2">'
            '<c r="A2" t="inlineStr"><is><t>BlockSparse-Ours</t></is></c>'
            '<c r="B2"><v>74.0</v></c><c r="C2"><v>0.99</v></c>'
            "</row>"
            '<row r="5">'
            '<c r="A5" t="inlineStr"><is><t>UncachedTotal</t></is></c>'
            '<c r="B5"><f>SUM(B2:B4)</f></c>'
            "</row>"
            "</sheetData></worksheet>",
        )

    xb = ingest_bundle([sparse_xlsx, pdf_path, csv_path], f_dir / "combined_science_bundle.json")
    x_tbl = next(t for t in xb["tables"] if t["source_id"] == sparse_xlsx.name)
    assert [s["sheet_name"] for s in x_tbl["sheets"]] == ["MainBench", "CrossDomain"], "Relationship sheet names failed!"
    assert x_tbl["sheets"][0]["columns"] == ["Model", "Score", "Score_SD", "Score__2"], "Duplicate header disambiguation failed!"
    # Sparse row 6 (`D6=79.5`, `B6` absent) MUST land in `Score__2`, NEVER shifting into `Score`!
    row6 = next(r for r in x_tbl["sheets"][0]["rows"] if r["Model"] == "SparseRowOnlyD")
    assert row6["Score"] == "" and row6["Score__2"] == "79.5", f"Sparse cell shifted column: {row6}"
    assert any(u["issue_type"] == "xlsx_uncached_formula" for u in xb["uncertainties"]), "Missed uncached formula!"

    # Replot named subset using A1 range (`MainBench`, `A1:C4`) and verify cell provenance + data SHA-256!
    replot_meta = replot_chart(
        {
            "chart_type": "grouped_bar",
            "data_file": str(sparse_xlsx),
            "sheet_name": "MainBench",
            "cell_range": "A1:C4",
            "x_col": "Model",
            "y_cols": ["Score"],
            "err_cols": {"Score": "Score_SD"},
            "title": "MainBench A1 Subset Replot",
            "source_citation": "sparse_multisheet.xlsx#MainBench!A1:C4",
        },
        f_dir / "a1_replot.png",
    )
    assert replot_meta["data_sha256"] == _sha256(sparse_xlsx)
    assert any(cp["cell"] == "MainBench!B4" and cp["series"] == "Score" for cp in replot_meta["cell_provenance"]), (
        f"Missing MainBench!B4 cell provenance: {replot_meta['cell_provenance']}"
    )

    # 3. Strict Science Gate Rejection & Acceptance Tests:
    #    First verify a VALID integer (`64` candidate blocks) is ACCEPTED despite `64.3%` existing on the exact same page!
    valid_int_spec = f_dir / "valid_int_spec.json"
    atomic_write_json(
        valid_int_spec,
        {
            "meta": {"audience": "conference_talk", "duration_minutes": 2, "target_slide_count": 2, "language": "en"},
            "slides": [
                {
                    "slide_number": 1,
                    "narrative_role": "title",
                    "title": "Valid Integer Verification Deck",
                    "bullets": ["Evaluated across **n = 128** tasks"],
                    "speaking_seconds": 40,
                    "speaker_notes": "Intro slide.",
                    "evidence": [{"source_file": pdf_path.name, "locator": "p1"}],
                },
                {
                    "slide_number": 2,
                    "narrative_role": "method_architecture",
                    "title": "Partitioning L = 4096 into B = 64 yields 64 candidate blocks (k = 8)",
                    "bullets": ["Selects **k = 8** of **64** candidate blocks (**12.5%** active density)"],
                    "speaking_seconds": 80,
                    "speaker_notes": "Explains why integer 64 blocks is exact despite unrelated 64.3% on page 2.",
                    "evidence": [{"source_file": pdf_path.name, "locator": "p2"}],
                },
            ],
        },
    )
    vi_out = run_build_workflow(valid_int_spec, f_dir / "valid_int_out", source_bundle_override=f_dir / "combined_science_bundle.json")
    assert vi_out["audit_passed"] is True, f"Valid integer 64 was falsely rejected due to unrelated 64.3%: {vi_out}"

    # Now build adversarial deck testing EVERY required rejection:
    # - Swapped inequality (`p > 0.001` vs `p < 0.001`)
    # - Wrong variable (`k = 128` vs `n = 128` / `k = 8`)
    # - Wrong unit (`91.4 pp` vs `91.4%`)
    # - Cross-sheet borrowed uncertainty (`91.4 ± 0.99%`, where `0.99` is `BlockSparse-Ours` on `CrossDomain` sheet!)
    # - Reversed delta operand order in `claim_ledger.json` (`B2 - B4` claimed as `+2.8`)
    # - Nonexistent locator (`sparse_attention_paper.pdf#p99`)
    # - Figure-only evidence link on a slide with an independent headline assertion
    adv_sci_spec = f_dir / "adv_sci_spec.json"
    atomic_write_json(
        adv_sci_spec,
        {
            "meta": {"audience": "conference_talk", "duration_minutes": 3, "target_slide_count": 3, "language": "en"},
            "slides": [
                {
                    "slide_number": 1,
                    "narrative_role": "title",
                    "title": "Adversarial Science Matrix",
                    "bullets": ["Swapped inequality **p > 0.001** and wrong variable **k = 128**"],
                    "speaking_seconds": 60,
                    "speaker_notes": "Intro.",
                    "evidence": [{"source_file": pdf_path.name, "locator": "p3"}],
                },
                {
                    "slide_number": 2,
                    "narrative_role": "key_results",
                    "title": "Wrong unit 91.4 pp and cross-sheet uncertainty 91.4 ± 0.99",
                    "bullets": ["Raw metric written as **91.4 pp** and cross-sheet error **91.4 ± 0.99**"],
                    "speaking_seconds": 60,
                    "speaker_notes": "Tests % vs pp and sheet-isolated uncertainty.",
                    "evidence": [
                        {"source_file": sparse_xlsx.name, "locator": "MainBench!A1:C4"},
                        {"source_file": pdf_path.name, "locator": "p99"},
                    ],
                },
                {
                    "slide_number": 3,
                    "narrative_role": "key_results",
                    "title": "Headline claims 54.2% memory reduction without headline evidence link",
                    "bullets": ["Memory drops by **54.2%**"],
                    "figure": {"figure_id": "fig_only", "image_path": str(f_dir / "a1_replot.png")},
                    "speaking_seconds": 60,
                    "speaker_notes": "Evidence link covers only figure, not headline!",
                    "evidence": [{"claim_or_element": "figure", "source_file": sparse_xlsx.name, "locator": "MainBench!A1:C4"}],
                },
            ],
        },
    )
    adv_cl = f_dir / "adv_claim_ledger.json"
    atomic_write_json(
        adv_cl,
        {
            "claims": [
                {
                    "claim_id": "BAD_DELTA_DIR",
                    "slide_number": 2,
                    "source_file": sparse_xlsx.name,
                    "locator": "MainBench!B2:B4",
                    "delta_operands": ["MainBench!B2", "MainBench!B4"],
                    "value": "+2.8",
                }
            ]
        },
    )
    adv_sci_out = run_build_workflow(
        adv_sci_spec,
        f_dir / "adv_sci_out",
        source_bundle_override=f_dir / "combined_science_bundle.json",
        claim_ledger_path=adv_cl,
    )
    adv_aud = json.loads(Path(adv_sci_out["audit_report"]).read_text(encoding="utf-8"))
    found_issues = {e.get("issue_type") for e in adv_aud["errors"] if e.get("issue_type")}
    found_details = " | ".join(e.get("detail", "") for e in adv_aud["errors"])

    for req_issue in (
        "comparator_direction_mismatch",
        "variable_identity_mismatch",
        "unit_mismatch",
        "ungrounded_tolerance",
        "delta_value_or_direction_mismatch",
        "figure_only_evidence_for_headline_slide",
    ):
        assert req_issue in found_issues, f"Auditor missed '{req_issue}'! Found={found_issues}, details={found_details}"
    assert "p99" in found_details and "out of range" in found_details, f"Nonexistent page p99 not caught: {found_details}"

    # Duplicate slide_number & wrong slide_id in `slide_evidence_map.json` rejection
    tampered_ev = f_dir / "tampered_ev.json"
    ev_orig = json.loads((f_dir / "valid_int_out" / "slide_evidence_map.json").read_text(encoding="utf-8"))
    ev_orig["slides"][1]["slide_id"] = 999999
    ev_orig["slides"].append(dict(ev_orig["slides"][0]))
    atomic_write_json(tampered_ev, ev_orig)
    tampered_aud = audit_deck(
        f_dir / "valid_int_out" / "presentation.pptx",
        source_bundle_path=f_dir / "combined_science_bundle.json",
        evidence_map_path=tampered_ev,
    )
    t_details = " | ".join(e["detail"] for e in tampered_aud["errors"])
    assert not tampered_aud["passed"] and "slide_id=999999" in t_details and "duplicate" in t_details.lower()

    return {
        "twocol_reading_order_and_vector_table_verified": True,
        "multipanel_crop_without_column_bleed_verified": True,
        "rotated_pdf_page_crop_verified": True,
        "sparse_multisheet_xlsx_a1_and_uncached_formula_verified": True,
        "valid_integer_accepted_alongside_unrelated_decimal": True,
        "strict_science_rejection_matrix_verified": sorted(found_issues),
    }


def _test_typed_slots_fit_and_render_resilience(work_root: Path) -> dict[str, Any]:
    """Codex v3 P1.1 Release Test: left-picture/right-text, visual-only preserved picture slot, separate figure+table slots,
    inherited footer, nonexistent `strict_layout`, oversized merged cell `fit_error`, hidden slide, sparse cover,
    layered callout, broken declared renderer, rasterizer fallback keeping valid PDF, and corrupt/duplicate/stale PNGs."""
    g_dir = work_root / "scenario_g_p1_1_fit_and_render"
    g_dir.mkdir(parents=True, exist_ok=True)
    sample_img = _make_sample_png(g_dir / "slot_test.png", (15, 85, 150), "Typed Slot Visual")

    # 1. Craft custom template with custom OOXML layouts:
    #    - Layout A (`LeftPicRightText`): `pic` ph on LEFT (`x=0.5"`, `w=5.5"`), `body` ph on RIGHT (`x=6.5"`, `w=6.2"`), plus inherited `<a:fld type="slidenum">`!
    #    - Layout B (`VisualOnlySlot`): single deliberate `pic` ph at (`x=2.0"`, `y=1.8"`, `w=9.0"`, `h=4.6"`).
    #    - Layout C (`DualVisualPicAndTable`): `body` ph LEFT (`x=0.5"`, `w=3.8"`), `pic` ph MID (`x=4.6"`, `w=4.0"`), `tbl` ph RIGHT (`x=8.9"`, `w=3.9"`).
    prs_t = create_default_academic_template(language="zh")
    master = prs_t.slide_masters[0]

    # Inject `<a:fld type="slidenum">` onto master so inherited slide number detection is tested
    m_sp = master.shapes._spTree.add_textbox(
        999, "MasterSlideNum", int(Inches(11.5)), int(Inches(7.05)), int(Inches(1.3)), int(Inches(0.35))
    )
    m_p = m_sp.find(f".//{NS_A}p")
    m_fld = etree.SubElement(m_p, f"{NS_A}fld", id="{99999999-8888-7777-6666-555555555555}", type="slidenum")
    etree.SubElement(m_fld, f"{NS_A}t").text = "1"

    def _add_ph_xml(layout_obj: Any, sp_id: int, name: str, ph_type: str, ph_idx: int, l_in: float, t_in: float, w_in: float, h_in: float) -> None:
        x, y, cx, cy = int(Inches(l_in)), int(Inches(t_in)), int(Inches(w_in)), int(Inches(h_in))
        ph_xml = etree.fromstring(
            f'<p:sp xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            f'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            f'<p:nvSpPr><p:cNvPr id="{sp_id}" name="{name}"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
            f'<p:nvPr><p:ph type="{ph_type}" idx="{ph_idx}"/></p:nvPr></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
            f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
            f'<p:txBody><a:bodyPr/><a:lstStyle/><a:p/></p:txBody></p:sp>'
        )
        layout_obj.shapes._spTree.append(ph_xml)

    def _reset_layout_shapes(layout_obj: Any) -> None:
        for shp in list(layout_obj.shapes):
            shp._element.getparent().remove(shp._element)

    # Customize clean layouts in `prs_t` (`slide_layouts[5]`, `[6]`, `[7]`) with collision-free placeholder idx values
    lay_lr = prs_t.slide_layouts[5]
    lay_lr.name = "LeftPicRightText"
    _reset_layout_shapes(lay_lr)
    _add_ph_xml(lay_lr, 50, "Title 1", "title", 0, 0.5, 0.3, 12.3, 1.0)
    _add_ph_xml(lay_lr, 51, "Left Picture", "pic", 20, 0.5, 1.6, 5.5, 5.0)
    _add_ph_xml(lay_lr, 52, "Right Body", "body", 21, 6.5, 1.6, 6.2, 5.0)

    lay_vo = prs_t.slide_layouts[6]
    lay_vo.name = "VisualOnlySlot"
    _reset_layout_shapes(lay_vo)
    _add_ph_xml(lay_vo, 60, "Title 1", "title", 0, 0.5, 0.3, 12.3, 1.0)
    _add_ph_xml(lay_vo, 61, "Hero Picture Slot", "pic", 22, 2.0, 1.8, 9.0, 4.6)

    lay_dual = prs_t.slide_layouts[7]
    lay_dual.name = "DualVisualPicAndTable"
    _reset_layout_shapes(lay_dual)
    _add_ph_xml(lay_dual, 70, "Title 1", "title", 0, 0.5, 0.3, 12.3, 1.0)
    _add_ph_xml(lay_dual, 71, "Left Notes Body", "body", 23, 0.5, 1.6, 3.8, 5.0)
    _add_ph_xml(lay_dual, 72, "Mid Picture Slot", "pic", 24, 4.6, 1.6, 4.0, 5.0)
    _add_ph_xml(lay_dual, 73, "Right Table Slot", "tbl", 25, 8.9, 1.6, 3.9, 5.0)

    typed_tpl = g_dir / "typed_slots_template.pptx"
    prs_t.save(str(typed_tpl))

    # Test nonexistent `strict_layout=True` -> MUST raise ValueError!
    prs_check = Presentation(str(typed_tpl))
    strict_miss_rejected = False
    try:
        select_slide_layout(prs_check, "NonExistentLayoutName", "content", False, strict_layout=True)
    except ValueError:
        strict_miss_rejected = True
    assert strict_miss_rejected, "strict_layout=True failed to reject nonexistent layout name!"

    # Build a 4-slide deck testing Sparse Cover, LeftPicRightText (with CJK caption), VisualOnlySlot, and DualVisualPicAndTable
    slots_notes = g_dir / "slots_notes.md"
    slots_notes.write_text(
        "# Typed Slot Geometry & Metrics\n"
        "- 左栏图片 x < 400 pt，右栏正文 x >= 450 pt，纯视觉页 x >= 135 pt（图 1）。\n"
        "- 准确率 91.4%，延迟 1.42 ms。\n",
        encoding="utf-8",
    )
    slots_spec = g_dir / "typed_slots_spec.json"
    atomic_write_json(
        slots_spec,
        {
            "meta": {"audience": "conference_talk", "duration_minutes": 4, "target_slide_count": 4, "language": "zh"},
            "slides": [
                {
                    "slide_number": 1,
                    "narrative_role": "title",
                    "layout": "Title Slide",
                    "title": "极简封面：长序列动态路由",
                    "bullets": [],
                    "speaking_seconds": 30,
                    "speaker_notes": "Sparse cover slide with concise title only.",
                    "evidence": [{"source_file": slots_notes.name, "locator": "L1"}],
                },
                {
                    "slide_number": 2,
                    "narrative_role": "key_results",
                    "layout": "LeftPicRightText",
                    "strict_layout": True,
                    "title": "左图右文槽位绑定：图片落左栏（x < 400 pt），正文落右栏（x >= 450 pt）",
                    "bullets": ["**槽位一致性**：正文严格写入右侧 `BODY` 占位符，绝不误入左侧 `PICTURE` 框"],
                    "figure": {"figure_id": "f_lr", "image_path": str(sample_img), "caption": "图 1：中文长图注自适应排版核验"},
                    "speaking_seconds": 70,
                    "speaker_notes": "Verifies left picture and right text placement plus inherited master slidenum.",
                    "evidence": [{"source_file": slots_notes.name, "locator": "L2"}],
                },
                {
                    "slide_number": 3,
                    "narrative_role": "method_architecture",
                    "layout": "VisualOnlySlot",
                    "strict_layout": True,
                    "title": "纯视觉页保留模板自定义 PICTURE 占位符几何框（x >= 135 pt）",
                    "bullets": [],
                    "figure": {"figure_id": "f_vo", "image_path": str(sample_img)},
                    "speaking_seconds": 70,
                    "speaker_notes": "Verifies visual-only slide preserves the deliberate Hero Picture Slot geometry.",
                    "evidence": [{"source_file": slots_notes.name, "locator": "L2"}],
                },
                {
                    "slide_number": 4,
                    "narrative_role": "key_results",
                    "layout": "DualVisualPicAndTable",
                    "strict_layout": True,
                    "title": "独立双视觉槽位：中栏放置图片，右栏放置原生表格，互不堆叠",
                    "bullets": ["**三栏协同**：左文 + 中图 + 右表"],
                    "figure": {"figure_id": "f_dual", "image_path": str(sample_img)},
                    "table": {"headers": ["指标", "数值"], "rows": [["准确率", "91.4%"], ["延迟", "1.42 ms"]]},
                    "speaking_seconds": 70,
                    "speaker_notes": "Verifies separate PICTURE and TABLE slots receive distinct objects side-by-side.",
                    "evidence": [{"source_file": slots_notes.name, "locator": "L3"}],
                },
            ],
        },
    )
    slots_out = run_build_workflow(slots_spec, g_dir / "slots_out", sources=[slots_notes], template_pptx=typed_tpl)
    assert slots_out["audit_passed"] is True, f"Typed slots deck failed audit: {slots_out}"
    slots_info = inspect_pptx(Path(slots_out["presentation_pptx"]))

    # Assert Slide 2: picture on LEFT (`left_pt < 250`), body text on RIGHT (`left_pt > 450`), and zero duplicate custom footer!
    s2_pic_x = slots_info["slides"][1]["images"][0]["left_pt"]
    s2_body_x = next(sh["left_pt"] for sh in slots_info["slides"][1]["shapes"] if sh.get("paragraphs") and "槽位一致性" in " ".join(sh["paragraphs"]))
    assert s2_pic_x < 250.0 and s2_body_x > 450.0, f"LeftPicRightText misbound: pic_x={s2_pic_x}, body_x={s2_body_x}"
    assert not any(sh["name"] == "AcademicFooterCounter" for sh in slots_info["slides"][1]["shapes"]), (
        "Custom footer counter was drawn despite inherited master <a:fld type='slidenum'>!"
    )

    # Assert Slide 3 (VisualOnlySlot): preserved Hero Picture Slot (`x=2.0"=144pt`, NOT generic `0.09*w_pt=86pt`!)
    s3_pic_x = slots_info["slides"][2]["images"][0]["left_pt"]
    assert s3_pic_x >= 140.0, f"Visual-only slide destroyed custom PICTURE slot geometry (left_pt={s3_pic_x} < 140pt)!"

    # Assert Slide 4 (DualVisualPicAndTable): figure in middle (`320 <= x <= 480`), table on right (`x >= 620`)!
    s4_pic_x = slots_info["slides"][3]["images"][0]["left_pt"]
    s4_tbl_x = next(sh["left_pt"] for sh in slots_info["slides"][3]["shapes"] if sh.get("table_rows"))
    assert 320.0 <= s4_pic_x <= 500.0 and s4_tbl_x >= 620.0, f"Separate figure/table slots not honored: pic={s4_pic_x}, tbl={s4_tbl_x}"

    # 2. Intentionally oversized merged table cell MUST produce a structured `fit_error` (`table_cell_overflow`)!
    overflow_prs = Presentation(str(slots_out["presentation_pptx"]))
    # Add an intentionally layered empty background card + a hidden slide + an oversized merged table on another test copy
    layered_prs = Presentation(str(slots_out["presentation_pptx"]))
    bg_card = layered_prs.slides[1].shapes.add_shape(1, Inches(6.4), Inches(1.5), Inches(6.4), Inches(5.1))
    bg_card.text = ""  # Empty decorative background panel behind right-column text -> must NOT trigger overlap error!
    layered_prs.slides[3]._element.set("show", "0")  # Hidden slide 4
    layered_pptx = g_dir / "layered_and_hidden.pptx"
    layered_prs.save(str(layered_pptx))

    # Re-render & audit `layered_and_hidden.pptx` -> sparse cover (Slide 1), layered background card (Slide 2), hidden slide (Slide 4) must pass!
    lh_rman = g_dir / "lh_render" / "render_manifest.json"
    render_deck_previews(layered_pptx, g_dir / "lh_render" / "presentation.pdf", g_dir / "lh_render" / "previews", manifest_out=lh_rman)
    lh_aud = audit_deck(layered_pptx, render_manifest_path=lh_rman)
    assert lh_aud["passed"] is True and lh_aud["hidden_slide_count"] == 1, f"Layered callout or sparse cover false-failed: {lh_aud}"

    # Oversized merged cell fit failure check
    ov_tbl_shp = overflow_prs.slides[0].shapes.add_table(2, 2, Inches(1.0), Inches(5.8), Inches(2.2), Inches(0.45))
    ov_tbl = ov_tbl_shp.table
    ov_tbl.cell(0, 0).text = "H1"
    ov_tbl.cell(0, 1).text = "H2"
    ov_tbl.cell(1, 0).merge(ov_tbl.cell(1, 1))
    ov_tbl.cell(1, 0).text = "超长合并单元格文本压测：" + ("动态块稀疏注意力在极窄极矮单元格中必然触发高度溢出门禁报警 " * 4)
    ov_pptx = g_dir / "oversized_merged_cell.pptx"
    overflow_prs.save(str(ov_pptx))
    ov_aud = audit_deck(ov_pptx)
    assert not ov_aud["passed"] and any(e.get("issue_type") == "table_cell_overflow" for e in ov_aud["errors"]), (
        f"Oversized merged table cell failed to trigger table_cell_overflow: {ov_aud['errors']}"
    )

    # 3. Render resilience checks:
    #    (a) Broken declared `office-renderer` with spaces in quoted path in `resources.yaml` -> probed & reported in `probe_warnings`!
    res_dir = g_dir / "dir with spaces"
    res_dir.mkdir(parents=True, exist_ok=True)
    broken_bin = res_dir / ("broken_soffice.cmd" if sys.platform.startswith("win") else "broken_soffice.sh")
    broken_bin.write_text("@echo off\r\nexit /b 127\r\n" if sys.platform.startswith("win") else "#!/bin/sh\nexit 127\n", encoding="utf-8")
    (res_dir / "resources.yaml").write_text(
        f'tools:\n  office-renderer:\n    command: "\\"{broken_bin.as_posix()}\\" --headless"\n',
        encoding="utf-8",
    )
    probed = resolve_render_binaries([res_dir])
    assert any("Declared office-renderer unusable" in w for w in probed["probe_warnings"]), f"Broken declared renderer not caught: {probed}"

    #    (b) Rasterizer (`pdftoppm`) failure AFTER valid PDF creation MUST fall back to PyMuPDF on the SAME valid PDF without altering PDF SHA-256!
    valid_pdf = Path(json.loads(lh_rman.read_text(encoding="utf-8"))["pdf_path"])
    pdf_sha_before = _sha256(valid_pdf)
    broken_ppm = res_dir / ("broken_pdftoppm.cmd" if sys.platform.startswith("win") else "broken_pdftoppm.sh")
    shutil.copy2(broken_bin, broken_ppm)
    rast_fb2 = _rasterize_valid_native_pdf(
        valid_pdf,
        pdf_render_argv=[str(broken_ppm)],
        previews_dir=g_dir / "rast_fb_previews2",
        dpi=120,
        remaining_budget_sec=20.0,
    )
    assert _sha256(valid_pdf) == pdf_sha_before, "Valid PDF was overwritten or altered during rasterizer fallback!"
    assert rast_fb2["pdf_rasterizer"] == "pymupdf" and rast_fb2["rasterizer_fallback_reason"] is not None
    assert len(rast_fb2["png_paths"]) in {3, 4}

    #    (c) Inject corrupt PNG, duplicate PNG path, and stale extra `slide_99.png` -> verify distinct attributable audit errors!
    corrupt_dir = g_dir / "corrupt_render_test"
    shutil.copytree(g_dir / "lh_render", corrupt_dir)
    c_rman_path = corrupt_dir / "render_manifest.json"
    c_rman = json.loads(c_rman_path.read_text(encoding="utf-8"))
    # Write corrupt bytes into slide_02.png, duplicate slide_01.png path, and drop stale slide_99.png in previews/
    bad_png = corrupt_dir / "previews" / "slide_02.png"
    bad_png.write_bytes(b"NOT_A_VALID_PNG_HEADER")
    stale_png = corrupt_dir / "previews" / "slide_99.png"
    shutil.copy2(corrupt_dir / "previews" / "slide_01.png", stale_png)
    c_rman["png_paths"] = [
        str((corrupt_dir / "previews" / "slide_01.png").resolve()),
        str(bad_png.resolve()),
        str((corrupt_dir / "previews" / "slide_01.png").resolve()),  # Duplicate path!
        str((corrupt_dir / "previews" / "slide_04.png").resolve()),
    ]
    atomic_write_json(c_rman_path, c_rman)
    c_aud = audit_deck(layered_pptx, render_manifest_path=c_rman_path)
    c_issue_types = {e.get("issue_type") for e in c_aud["errors"]}
    assert "duplicate_preview_png_paths" in c_issue_types, f"Missed duplicate PNG paths: {c_issue_types}"
    assert "missing_or_corrupt_preview_png" in c_issue_types, f"Missed corrupt PNG decode failure: {c_issue_types}"
    assert "stale_extra_preview_pngs" in c_issue_types, f"Missed stale extra slide_99.png: {c_issue_types}"

    return {
        "left_pic_right_text_and_visual_only_slot_verified": True,
        "separate_figure_and_table_slots_verified": True,
        "inherited_footer_and_strict_layout_error_verified": True,
        "oversized_merged_cell_fit_error_verified": True,
        "layered_callout_sparse_cover_hidden_slide_verified": True,
        "broken_renderer_probe_and_pdf_preserving_rasterizer_fallback_verified": True,
        "corrupt_duplicate_and_stale_png_detection_verified": True,
    }


def run_benchmark(work_root: Path) -> dict[str, Any]:
    work_root = work_root.resolve()
    work_root.mkdir(parents=True, exist_ok=True)
    fixtures_dir = work_root / "fixtures"
    pdf_path, csv_path, ablation_csv = _create_synthetic_paper_and_csv(fixtures_dir)
    tpl_path = _create_custom_master_template_with_demo_slide(fixtures_dir / "custom_lab_template.pptx")

    # -------------------------------------------------------------------------
    # Scenario A: 3-Action `prepare -> run -> finalize` Fresh 6-Slide Template Build
    # -------------------------------------------------------------------------
    scen_a_dir = work_root / "scenario_a_fresh_build"
    scen_a_input = scen_a_dir / "input"
    scen_a_input.mkdir(parents=True, exist_ok=True)
    for f_in in (pdf_path, csv_path, ablation_csv):
        shutil.copy2(f_in, scen_a_input / f_in.name)
    shutil.copy2(tpl_path, scen_a_input / "template.pptx")

    case_a_path = scen_a_input / "case.json"
    atomic_write_json(
        case_a_path,
        {
            "case_id": "bench-case-fresh-01",
            "template_pptx": "template.pptx",
            "constraints": {"slide_count": 6, "duration_minutes": 8, "audience": "conference_talk", "language": "zh"},
            "output_contract": {
                "type": "object",
                "additionalProperties": False,
                "required": ["case_id", "status", "deliverables", "presentation_summary", "sources", "uncertainty", "change_records"],
                "properties": {
                    "case_id": {"type": "string"},
                    "status": {"type": "string", "enum": ["success", "partial", "failed"]},
                    "deliverables": {"type": "object"},
                    "presentation_summary": {"type": "object"},
                    "sources": {"type": "array"},
                    "uncertainty": {"type": "array"},
                    "change_records": {"type": "array"},
                },
            },
        },
    )
    res_a_json = scen_a_dir / "output" / "result.json"
    prep_a = run_prepare_workflow(case_a_path, scen_a_dir / "output", scen_a_dir / "work", res_a_json)
    assert prep_a["status"] == "prepared" and Path(prep_a["compact_inventory_json"]).is_file()

    spec_a = {
        "meta": {"footer_text": "BlockSparse-Ours | Conference Talk (8 min)"},
        "slides": [
            {
                "slide_number": 1,
                "narrative_role": "title",
                "layout": "Title Slide",
                "title": "面向低延迟长序列建模的动态块稀疏路由注意力",
                "subtitle": "Dynamic Block-Sparse Routing (L = 4096, n = 128 评测任务)",
                "bullets": ["核心突破：Top-1 准确率达 **91.4%**，推理延迟降至 **1.42 ms**（**2.83x** 加速）"],
                "speaking_seconds": 35,
                "speaker_notes": "各位同行好，今天汇报我们针对长序列推理延迟瓶颈提出的动态块稀疏路由机制，在保持高精度的同时显著降低了显存和计算开销。",
                "evidence": [{"claim_id": "A1", "source_file": pdf_path.name, "locator": "p1"}, {"claim_id": "A1b", "source_file": pdf_path.name, "locator": "p3"}],
            },
            {
                "slide_number": 2,
                "narrative_role": "motivation_problem",
                "layout": "Title and Content",
                "title": "稠密注意力在 L = 4096 下耗时 4.02 ms，静态稀疏损失 0.7% 精度",
                "bullets": [
                    "**二次复杂度瓶颈**：在序列长度 **L = 4096**、**n = 128** 项任务上，Dense-Transformer 延迟达 **4.02 ± 0.12 ms**",
                    "**静态近似失真**：Linformer-64 虽将延迟降至 **2.15 ± 0.08 ms**，但准确率跌至 **87.9%**（下降 **0.7%**）",
                ],
                "speaking_seconds": 85,
                "speaker_notes": "我们先看问题背景：当输入长度扩展到四千以上时，传统全注意力成为实时闭环推理的最大阻碍；而固定掩码无法自适应内容变化。",
                "evidence": [
                    {"claim_id": "A2a", "source_file": pdf_path.name, "locator": "p1"},
                    {"claim_id": "A2b", "source_file": csv_path.name, "locator": "A1:E4"},
                ],
            },
            {
                "slide_number": 3,
                "narrative_role": "method_architecture",
                "layout": "Title and Content",
                "title": "动态 Top-k 块路由仅激活 12.5% 注意力块并融合 128-token 局部窗口",
                "bullets": [
                    "**分块候选划分**：将 **L = 4096** 序列切分为 **B = 64** 的 **64** 个候选特征块",
                    "**轻量路由筛选**：Top-k 路由器动态选取 **k = 8** 个高相关块，仅保留 **12.5%** 计算密度与 **128**-token 局部先验",
                ],
                "figure": {
                    "figure_id": "fig1_arch_inline",
                    "mode": "crop_pdf_figure",
                    "pdf_path": str(scen_a_input / pdf_path.name),
                    "page": 2,
                    "caption_anchor": "Figure 1",
                    "caption": "图 1：三阶段动态块稀疏路由架构（原论文矢量图裁切）",
                    "source_citation": "sparse_attention_paper.pdf#p2",
                },
                "speaking_seconds": 100,
                "speaker_notes": "右侧架构图直接裁切自原论文图一：轻量块打分器挑出最关键的八个远距区块，配合局部窗口一次性融合计算。",
                "evidence": [{"claim_id": "A3", "source_file": pdf_path.name, "locator": "p2"}],
            },
            {
                "slide_number": 4,
                "narrative_role": "key_results",
                "layout": "Title and Content",
                "title": "主实验准确率提升至 91.4%（+2.8%），推理延迟降至 1.42 ms（2.83x 加速）",
                "bullets": [
                    "**精度显著领先**：BlockSparse-Ours 达到 **91.4 ± 0.3%**（较稠密基线 **88.6 ± 0.4%** 提升 **+2.8%**，**p < 0.001**）",
                    "**延迟与显存双降**：单批延迟由 **4.02 ± 0.12 ms** 降至 **1.42 ± 0.05 ms**（**2.83x** 加速），显存占用下降 **54.2%**",
                ],
                "figure": {
                    "figure_id": "fig2_acc_inline",
                    "mode": "replot_from_data",
                    "chart_type": "grouped_bar",
                    "data_file": str(scen_a_input / csv_path.name),
                    "x_col": "Method",
                    "y_cols": ["Top1_Accuracy"],
                    "err_cols": {"Top1_Accuracy": "Acc_Err"},
                    "title": "Top-1 Accuracy (%) Across Attention Mechanisms (n = 128)",
                    "y_label": "Top-1 Accuracy (%)",
                    "y_lim": [82, 95],
                    "caption": "图 2：主实验准确率重绘对比（误差棒 ± SD, n = 128）",
                    "source_citation": "benchmark_results.csv#A1:C4",
                },
                "speaking_seconds": 100,
                "speaker_notes": "请看右图误差棒对比：动态路由不仅未掉点，反而因抑制长程无关噪声比全注意力高出二点八个百分点。",
                "evidence": [
                    {"claim_id": "A4a", "source_file": csv_path.name, "locator": "A1:E4"},
                    {"claim_id": "A4b", "source_file": pdf_path.name, "locator": "p3"},
                ],
            },
            {
                "slide_number": 5,
                "narrative_role": "ablation_comparison",
                "layout": "Title and Content",
                "title": "消融实验证实去除动态路由（-1.7%）与局部窗口（-3.2%）均导致显著掉点",
                "bullets": [
                    "**去除动态路由**：准确率降至 **89.7%**（变化 **-1.7%**），证明内容自适应筛选优于固定跨步",
                    "**去除局部窗口先验**：准确率降至 **88.2%**（变化 **-3.2%**）；随机均匀掩码仅 **85.1%**（变化 **-6.3%**）",
                ],
                "table": {
                    "headers": ["模型变体", "Top-1 准确率 (%)", "相对完整版变化 (%)"],
                    "rows": [
                        ["Full BlockSparse-Ours", "91.4%", "基线对照"],
                        ["w/o Dynamic Routing", "89.7%", "-1.7%"],
                        ["w/o Local Window Prior", "88.2%", "-3.2%"],
                        ["Uniform Random Mask", "85.1%", "-6.3%"],
                    ],
                    "caption": "表 1：关键组件消融对比",
                    "source_citation": "ablation_study.csv#A1:B5",
                },
                "speaking_seconds": 90,
                "speaker_notes": "右侧原生可编辑表格逐项剥离核心模块，清晰证明远距动态筛选与局部连续先验缺一不可。",
                "evidence": [
                    {"claim_id": "A5a", "source_file": ablation_csv.name, "locator": "A1:B5"},
                    {"claim_id": "A5b", "source_file": pdf_path.name, "locator": "p3"},
                ],
            },
            {
                "slide_number": 6,
                "narrative_role": "limitations_and_conclusion",
                "layout": "Title and Content",
                "title": "适用边界与总结：L < 512 短序列存在 0.18 ms 路由开销，长序列优势明确",
                "bullets": [
                    "**短序列适用边界**：当 **L < 512** 时，路由器调度耗时 **0.18 ms** 抵消稀疏核收益，建议退回稠密算子",
                    "**硬件范围与总结**：基于单节点 A100（**80 GB**），在 **L = 4096** 达成 **91.4%** 准确率与 **1.42 ms** 延迟",
                ],
                "speaking_seconds": 70,
                "speaker_notes": "最后交代清楚方法边界：五百一十二长度以下短文本不启用稀疏路由，工程上线按序列长度自动分流。",
                "evidence": [
                    {"claim_id": "A6a", "source_file": pdf_path.name, "locator": "p3"},
                    {"claim_id": "A6b", "source_file": pdf_path.name, "locator": "p1"},
                ],
            },
        ],
    }
    spec_a_path = scen_a_dir / "work" / "author_plan.json"
    atomic_write_json(spec_a_path, spec_a)

    build_out = run_unified_workflow(
        plan_or_spec_path=spec_a_path,
        out_dir=scen_a_dir / "output",
        case_json=case_a_path,
        result_json=res_a_json,
        work_dir_override=scen_a_dir / "work",
    )
    assert build_out["status"] == "success" and build_out["audit_passed"] is True, f"Scenario A failed: {build_out}"
    assert build_out["slide_count"] == 6 and len(build_out["preview_pngs"]) == 6
    # Verify author's input file was NOT mutated by frozen constraint compilation!
    assert "case_id" not in json.loads(spec_a_path.read_text(encoding="utf-8")), "Author spec file was mutated in-place!"

    # -------------------------------------------------------------------------
    # Scenario B: Multi-Round Surgical Edit (`v0 -> v1 -> v2`) + Rollback
    # -------------------------------------------------------------------------
    scen_b_dir = work_root / "scenario_b_surgical_edit"
    scen_b_dir.mkdir(parents=True, exist_ok=True)
    v0_pptx = scen_b_dir / "starting_v0.pptx"
    shutil.copy2(scen_a_dir / "output" / "presentation.pptx", v0_pptx)
    shutil.copy2(scen_a_dir / "output" / "slide_evidence_map.json", scen_b_dir / "slide_evidence_map.json")
    v0_info = inspect_pptx(v0_pptx)
    s4_orig_sid = v0_info["slides"][3]["slide_id"]

    plan_b_v1 = scen_b_dir / "plan_v1.json"
    atomic_write_json(
        plan_b_v1,
        {
            "version_tag": "v1",
            "target_slide_count": 6,
            "language": "en",
            "operations": [
                {
                    "op": "update_slide",
                    "slide_id": s4_orig_sid,
                    "title": "Key Result: 91.4% Top-1 Accuracy (+2.8%) at 1.42 ms Latency (2.83x Speedup)",
                    "speaker_notes": "Translated Slide 4 headline to English for international review while keeping verbatim metrics.",
                    "evidence": [
                        {"claim_id": "B1", "source_file": csv_path.name, "locator": "A1:E4"},
                        {"claim_id": "B2", "source_file": pdf_path.name, "locator": "p3"},
                    ],
                    "rationale": "Switch Slide 4 headline to English by persistent slide_id.",
                },
                {
                    "op": "reorder_slides",
                    "new_order": [1, 2, 4, 3, 5, 6],
                    "rationale": "Lead with main result before architecture diagram.",
                },
            ],
        },
    )
    b_v1 = run_edit_workflow(
        input_pptx=v0_pptx,
        plan_path=plan_b_v1,
        out_dir=scen_b_dir / "output",
        source_bundle_override=scen_a_dir / "work" / "source_bundle.json",
    )
    assert b_v1["status"] == "success" and b_v1["diff_summary"]["untouched"] == 5 and b_v1["diff_summary"]["reordered"] == 2
    v1_sha = _sha256(Path(b_v1["presentation_pptx"]))
    rb_b_v0 = run_rollback_workflow(
        Path(b_v1["version_ledger_json"]), "v0", Path(b_v1["presentation_pptx"]), work_dir_override=scen_a_dir / "work"
    )
    assert rb_b_v0["verified_sha256"] == _sha256(v0_pptx)
    rb_b_v1 = run_rollback_workflow(
        Path(b_v1["version_ledger_json"]), "v1", Path(b_v1["presentation_pptx"]), work_dir_override=scen_a_dir / "work"
    )
    assert rb_b_v1["verified_sha256"] == v1_sha

    # -------------------------------------------------------------------------
    # Scenarios D, E, F, G: Full Codex v3 Forensic Release Verification Suite
    # -------------------------------------------------------------------------
    res_p0_1 = _test_opc_rebind_and_surgical_identities(work_root, pdf_path, csv_path)
    res_p0_2 = _test_contract_projection_and_revision_coherence(work_root, pdf_path, csv_path)
    res_p0_3 = _test_two_col_rotated_pdf_sparse_xlsx_and_science_gates(work_root, pdf_path, csv_path)
    res_p1_1 = _test_typed_slots_fit_and_render_resilience(work_root)

    report = {
        "benchmark_passed": True,
        "scenario_a_3action_fresh_build": {
            "slide_count": build_out["slide_count"],
            "renderer_tier": build_out["renderer_tier"],
            "audit_metrics": build_out["audit_metrics"],
            "author_spec_unmutated": True,
        },
        "scenario_b_surgical_edit_and_rollback": {
            "untouched_slides": b_v1["diff_summary"]["untouched"],
            "reordered_slides": b_v1["diff_summary"]["reordered"],
            "rollback_v0_and_v1_sha256_exact": True,
        },
        "codex_v3_p0_1_opc_rebind_and_identities": res_p0_1,
        "codex_v3_p0_2_contract_and_revision_coherence": res_p0_2,
        "codex_v3_p0_3_sources_and_claim_verification": res_p0_3,
        "codex_v3_p1_1_typed_slots_fit_and_render_resilience": res_p1_1,
    }
    (work_root / "self_benchmark_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description="Run comprehensive v4.0 release benchmark outside submission directory")
    ap.add_argument("--work-dir", type=Path, default=None, help="Scratch directory for temporary binary outputs")
    args = ap.parse_args()

    if args.work_dir:
        parent=args.work_dir.resolve()
        parent.mkdir(exist_ok=True,parents=True)
        # Avoid replaying a previous version ledger when the same scratch path is reused.
        isolated=Path(tempfile.mkdtemp(prefix="repeat_",dir=parent)) if any(parent.iterdir()) else parent
        rep = run_benchmark(isolated)
        if isolated!=parent:
            rep["isolated_attempt"]=isolated.name
    else:
        with tempfile.TemporaryDirectory(prefix="ppt_skill_bench_v4_") as td:
            rep = run_benchmark(Path(td))

    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if rep["benchmark_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
