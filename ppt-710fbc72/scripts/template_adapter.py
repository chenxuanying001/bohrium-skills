#!/usr/bin/env python3
"""True OpenXML Master/Layout Adapter & Transitive OPC Part-Graph Migrator (`template_adapter.py` v3.0).

Key v3 Technical Guarantees:
1. Lossless Transitive OPC Part-Graph Migration: Clones native charts (XY scatter with nonuniform X,
   combo plots + secondary axes, blank-vs-zero caches, error bars, embedded `.xlsx` workbooks),
   nested groups + connected connectors (`a:stCxn`/`a:endCxn` ID remapping), SmartArt (`dgm:relIds`),
   OLE objects, and cropped/rotated/SVG-backed (`asvg:svgBlip`) pictures with fresh `PackURI`s.
2. Rich-Text Run Preservation: Preserves superscripts/subscripts (`baseline`), bold/italic math
   emphasis, external hyperlinks (`a:hlinkClick`), and non-cover subtitles in strict ISO/IEC 29500
   `CT_TextCharacterProperties` element order.
3. Multi-Master Part-Identity Layout Selection & Demo Scrubbing: Selects layouts unambiguously by
   `layout_partname`, honors per-layout `<p:clrMapOvr>` light/dark contrast, scrubs inherited demo
   textboxes on masters/layouts, and preserves valid inherited footer/page-number geometry without
   writing redundant `<a:xfrm>` overrides.
4. Positive Fit Checks & Bounded Per-Row Table Sizing: Measures wrapped cell height per column span
   with bounded column widths (`sum == table_width`) at `>= 12.0 pt`, returning named `fit_failures`
   when content exceeds capacity at readability floors after deterministic layout repair.
"""
from __future__ import annotations

import copy
import io
from pathlib import Path
from typing import Any

from lxml import etree  # type: ignore
from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData, XyChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.opc.package import Part
from pptx.opc.packuri import PackURI
from pptx.oxml.ns import qn
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Emu, Pt

from slide_planner import estimate_wrapped_lines
from template_inspector import (
    _inspect_rich_runs,
    DEMO_TEXT_MARKERS,
    EMU_PER_PT,
    NS,
    hex_to_rgb,
    resolve_placeholder_bbox,
    wcag_contrast_ratio,
)

BODY_FONT_LADDER_PT = [19.0, 17.5, 16.0, 15.0, 14.0]
TITLE_FONT_LADDER_PT = [26.0, 24.0, 22.0, 20.0]
COVER_TITLE_LADDER_PT = [34.0, 30.0, 27.0, 24.0]
REL_NS_PREFIX = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def _clear_existing_slides(prs: Presentation) -> int:
    """Safely remove pre-existing sample slides while preserving masters, layouts, and themes."""
    sld_id_lst = prs.slides._sldIdLst
    dropped_rids: set[str] = set()
    dropped_num_ids: set[str] = set()
    removed = 0
    for sld_id in list(sld_id_lst):
        r_id = sld_id.rId
        num_id = sld_id.get("id")
        if num_id:
            dropped_num_ids.add(str(num_id))
        sld_id_lst.remove(sld_id)
        dropped_rids.add(r_id)
        removed += 1
    if dropped_rids or dropped_num_ids:
        r_id_attr = qn("r:id")
        for el in list(prs._element.iter()):
            local_t = el.tag.split("}")[-1]
            if el.get(r_id_attr) in dropped_rids and el.tag != qn("p:sldId"):
                parent = el.getparent()
                if parent is not None:
                    parent.remove(el)
            elif local_t == "sldId" and el.get("id") in dropped_num_ids:
                parent = el.getparent()
                if parent is not None:
                    parent.remove(el)
        for r_id in dropped_rids:
            try:
                prs.part.drop_rel(r_id)
            except KeyError:
                pass
    return removed


def _scrub_inherited_demo_shapes(prs: Presentation) -> list[str]:
    """Remove non-placeholder instructional demo textboxes from masters/layouts while keeping logos/chrome."""
    removed_names: list[str] = []
    for m_idx, master in enumerate(prs.slide_masters):
        for shp in list(master.shapes):
            if getattr(shp, "is_placeholder", False):
                continue
            if getattr(shp, "has_text_frame", False):
                txt = shp.text_frame.text.strip().lower()
                if txt and any(dm in txt for dm in DEMO_TEXT_MARKERS):
                    parent = shp._element.getparent()
                    if parent is not None:
                        parent.remove(shp._element)
                        removed_names.append(f"master[{m_idx}]:{shp.name}")
        for l_idx, layout in enumerate(master.slide_layouts):
            for shp in list(layout.shapes):
                if getattr(shp, "is_placeholder", False):
                    continue
                if getattr(shp, "has_text_frame", False):
                    txt = shp.text_frame.text.strip().lower()
                    if txt and any(dm in txt for dm in DEMO_TEXT_MARKERS):
                        parent = shp._element.getparent()
                        if parent is not None:
                            parent.remove(shp._element)
                            removed_names.append(f"layout[{m_idx}.{l_idx}]:{shp.name}")
    return removed_names


def _next_unique_shape_id(slide) -> int:
    max_id = 1
    for el in slide.shapes._spTree.iter():
        if el.tag.endswith("cNvPr") and el.get("id", "").isdigit():
            max_id = max(max_id, int(el.get("id")))
    return max_id + 1


def _insert_shape_before_extlst(sp_tree, element) -> None:
    ext_lst = sp_tree.find(qn("p:extLst"))
    if ext_lst is not None:
        sp_tree.insert(list(sp_tree).index(ext_lst), element)
    else:
        sp_tree.append(element)


def _scrub_rel_attrs(element) -> None:
    for node in element.iter():
        for attr in list(node.attrib.keys()):
            if attr.startswith(REL_NS_PREFIX):
                del node.attrib[attr]


def _existing_pack_uris(pkg: Any) -> set[str]:
    uris: set[str] = set()
    try:
        for p in pkg.iter_parts():
            uris.add(str(p.partname))
    except Exception:
        pass
    return uris


def _clone_opc_part_graph(
    src_part: Any,
    dst_pkg: Any,
    memo: dict[str, Any],
    used_uris: set[str],
    counter: list[int],
) -> Any:
    """Recursively clone an OPC part and ALL its transitive dependencies (`ChartPart`, `.xlsx`,
    SmartArt `data`/`layout`/`style`/`colors`, `.svg`/`.emf` vector media) into `dst_pkg`."""
    src_key = str(src_part.partname)
    if src_key in memo:
        return memo[src_key]

    p_str = src_key
    stem, dot, ext = p_str.rpartition(".")
    while True:
        counter[0] += 1
        cand_uri = f"{stem}_m{counter[0]}.{ext}" if dot else f"{p_str}_m{counter[0]}"
        if cand_uri not in used_uris:
            used_uris.add(cand_uri)
            new_uri = PackURI(cand_uri)
            break

    blob = src_part.blob
    new_part = Part(new_uri, src_part.content_type, dst_pkg, blob)
    memo[src_key] = new_part

    rid_map: dict[str, str] = {}
    for old_rid, rel in src_part.rels.items():
        if rel.is_external:
            rid_map[old_rid] = new_part.relate_to(rel.target_ref, rel.reltype, is_external=True)
        else:
            # Avoid cloning another slide part if a chart/shape had an internal slide jump
            if "slide" in str(rel.reltype).lower() and "slidelayout" not in str(rel.reltype).lower():
                continue
            child_new = _clone_opc_part_graph(rel.target_part, dst_pkg, memo, used_uris, counter)
            rid_map[old_rid] = new_part.relate_to(child_new, rel.reltype)

    if rid_map and ("xml" in str(src_part.content_type).lower() or p_str.lower().endswith((".xml", ".svg"))):
        try:
            root = etree.fromstring(blob)
            for node in root.iter():
                for attr_k in list(node.attrib.keys()):
                    if attr_k.startswith(REL_NS_PREFIX):
                        ov = node.get(attr_k)
                        if ov in rid_map:
                            node.set(attr_k, rid_map[ov])
            new_part._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        except Exception:
            pass

    return new_part


def _remap_shape_ids_and_connectors(el: Any, slide) -> int:
    """Assign fresh unique `cNvPr id`s across nested groups/shapes and remap `<a:stCxn>`/`<a:endCxn>`."""
    next_id = _next_unique_shape_id(slide)
    id_map: dict[str, str] = {}
    top_assigned = next_id

    for idx_n, node in enumerate(el.iter()):
        if node.tag.endswith("cNvPr"):
            old_id = node.get("id")
            new_id_str = str(next_id)
            if idx_n == 0 or top_assigned == next_id:
                top_assigned = next_id
            if old_id:
                id_map[old_id] = new_id_str
            node.set("id", new_id_str)
            next_id += 1

    if id_map:
        for node in el.iter():
            local_t = node.tag.split("}")[-1]
            if local_t in {"stCxn", "endCxn"}:
                ref_id = node.get("id")
                if ref_id in id_map:
                    node.set("id", id_map[ref_id])
    return top_assigned


def _set_outer_xfrm_box(el: Any, left: int, top: int, width: int, height: int) -> None:
    """Update ONLY the top-level `<p:xfrm>` or `<a:xfrm>` outer box, preserving group `<a:chOff>`/`<a:chExt>` and `rot`."""
    local_root = el.tag.split("}")[-1]
    xfrm = None
    if local_root == "graphicFrame":
        xfrm = el.find(qn("p:xfrm"))
    elif local_root == "grpSp":
        g_pr = el.find(qn("p:grpSpPr"))
        if g_pr is not None:
            xfrm = g_pr.find(qn("a:xfrm"))
    else:
        sp_pr = el.find(qn("p:spPr"))
        if sp_pr is not None:
            xfrm = sp_pr.find(qn("a:xfrm"))

    if xfrm is not None:
        off = xfrm.find(qn("a:off"))
        if off is None:
            off = OxmlElement("a:off")
            xfrm.insert(0, off)
        off.set("x", str(int(left)))
        off.set("y", str(int(top)))

        ext = xfrm.find(qn("a:ext"))
        if ext is None:
            ext = OxmlElement("a:ext")
            xfrm.append(ext)
        ext.set("cx", str(int(width)))
        ext.set("cy", str(int(height)))


def _editable_diagram(src_slide, obj):
    """Make a single in-memory p:grpSp before remapping XML IDs and relationships.
    Child coordinates, editable text, arrow styling and connector endpoints survive.
    """
    from types import SimpleNamespace
    parts={int(s.shape_id):s for s in src_slide.shapes}
    ids=list(map(int,obj["member_shape_ids"]))
    if len(set(ids))!=len(ids) or not set(ids).issubset(parts):
        raise ValueError("Source diagram members changed. Inspect the starting deck again.")
    group=OxmlElement("p:grpSp")
    def child(parent,tag,**attrs):
        el=OxmlElement(tag)
        for k,v in attrs.items():
            el.set(k,str(int(v) if isinstance(v,int) else v))
        parent.append(el)
        return el
    nv=child(group,"p:nvGrpSpPr")
    child(nv,"p:cNvPr",id=max(parts)+1,name="Editable process")
    child(nv,"p:cNvGrpSpPr")
    child(nv,"p:nvPr")
    xfrm=child(child(group,"p:grpSpPr"),"a:xfrm")
    x,y,w,h=obj["orig_bbox_emu"]
    child(xfrm,"a:off",x=x,y=y)
    child(xfrm,"a:ext",cx=w,cy=h)
    child(xfrm,"a:chOff",x=x,y=y)
    child(xfrm,"a:chExt",cx=w,cy=h)
    for shp_id in ids:
        group.append(copy.deepcopy(parts[shp_id]._element))
    return SimpleNamespace(_element=group)


def _transplant_source_shape(
    src_slide: Any,
    src_shape: Any,
    dst_slide: Any,
    dst_prs: Presentation,
    target_box: tuple[int, int, int, int],
    opc_memo: dict[str, Any],
    used_uris: set[str],
    opc_counter: list[int],
) -> Any:
    """Transplant a source shape's XML + ALL transitive OPC relationships (`r:*`) onto `dst_slide`."""
    el = copy.deepcopy(src_shape._element)
    _remap_shape_ids_and_connectors(el, dst_slide)
    _set_outer_xfrm_box(el, target_box[0], target_box[1], target_box[2], target_box[3])

    for node in el.iter():
        for attr_k in list(node.attrib.keys()):
            if not attr_k.startswith(REL_NS_PREFIX):
                continue
            old_rid = node.get(attr_k)
            if not old_rid or old_rid not in src_slide.part.rels:
                continue
            rel = src_slide.part.rels[old_rid]
            if rel.is_external:
                new_rid = dst_slide.part.relate_to(rel.target_ref, rel.reltype, is_external=True)
            elif "image" in str(rel.reltype).lower() and not str(rel.target_part.partname).lower().endswith(".svg"):
                _, new_rid = dst_slide.part.get_or_add_image_part(io.BytesIO(rel.target_part.blob))
            elif "slide" in str(rel.reltype).lower() and "slidelayout" not in str(rel.reltype).lower():
                # Strip cross-slide internal jump rid that points to old presentation part
                del node.attrib[attr_k]
                continue
            else:
                cloned_part = _clone_opc_part_graph(
                    rel.target_part, dst_prs.part.package, opc_memo, used_uris, opc_counter,
                )
                new_rid = dst_slide.part.relate_to(cloned_part, rel.reltype)
            node.set(attr_k, new_rid)

    _insert_shape_before_extlst(dst_slide.shapes._spTree, el)
    return el


def _set_run_openxml_style(
    run,
    size_pt: float,
    bold: bool,
    latin_font: str,
    ea_font: str,
    hex_color: str,
    scheme_clr_key: str = "",
    italic: bool = False,
    baseline: int = 0,
    hyperlink_url: str | None = None,
    slide_part: Any = None,
) -> None:
    """Style run in strict ISO/IEC 29500 `CT_TextCharacterProperties` element order."""
    run.font.size = Pt(size_pt)
    run.font.bold = bold
    run.font.italic = italic
    r_pr = run._r.get_or_add_rPr()

    if baseline != 0:
        r_pr.set("baseline", str(int(baseline)))
    elif "baseline" in r_pr.attrib:
        del r_pr.attrib["baseline"]

    for tag in ("a:solidFill", "a:noFill", "a:gradFill", "a:latin", "a:ea", "a:cs", "a:hlinkClick"):
        old = r_pr.find(qn(tag))
        if old is not None:
            r_pr.remove(old)

    solid_fill = OxmlElement("a:solidFill")
    if scheme_clr_key:
        sch = OxmlElement("a:schemeClr")
        sch.set("val", scheme_clr_key)
        solid_fill.append(sch)
    else:
        r, g, b = hex_to_rgb(hex_color)
        srgb = OxmlElement("a:srgbClr")
        srgb.set("val", f"{r:02X}{g:02X}{b:02X}")
        solid_fill.append(srgb)

    latin_el = OxmlElement("a:latin")
    latin_el.set("typeface", latin_font)
    ea_el = OxmlElement("a:ea")
    ea_el.set("typeface", ea_font)
    cs_el = OxmlElement("a:cs")
    cs_el.set("typeface", latin_font)

    fill_idx = 0
    for idx, child in enumerate(list(r_pr)):
        if child.tag.split("}")[-1] in {"ln"}:
            fill_idx = idx + 1
    r_pr.insert(fill_idx, solid_fill)

    font_idx = len(list(r_pr))
    for idx, child in enumerate(list(r_pr)):
        if child.tag.split("}")[-1] in {"sym", "hlinkClick", "hlinkMouseOver", "rtl", "extLst"}:
            font_idx = idx
            break
    r_pr.insert(font_idx, cs_el)
    r_pr.insert(font_idx, ea_el)
    r_pr.insert(font_idx, latin_el)

    if hyperlink_url and slide_part is not None and hyperlink_url.startswith(("http://", "https://", "mailto:")):
        hl_rid = slide_part.relate_to(hyperlink_url, RT.HYPERLINK, is_external=True)
        hl_el = OxmlElement("a:hlinkClick")
        hl_el.set(qn("r:id"), hl_rid)
        ext_idx = len(list(r_pr))
        for idx, child in enumerate(list(r_pr)):
            if child.tag.split("}")[-1] in {"hlinkMouseOver", "rtl", "extLst"}:
                ext_idx = idx
                break
        r_pr.insert(ext_idx, hl_el)


def _clamp_box_to_canvas(
    left: int,
    top: int,
    width: int,
    height: int,
    slide_w: int,
    slide_h: int,
    pad_emu: int = int(6 * EMU_PER_PT),
) -> tuple[int, int, int, int]:
    l = max(pad_emu, min(left, slide_w - pad_emu * 3))
    t = max(pad_emu, min(top, slide_h - pad_emu * 3))
    w = max(pad_emu * 2, min(width, slide_w - l - pad_emu))
    h = max(pad_emu * 2, min(height, slide_h - t - pad_emu))
    return l, t, w, h


def _is_box_in_canvas(l: int, t: int, w: int, h: int, sw: int, sh: int) -> bool:
    tol = int(2 * EMU_PER_PT)
    return w > int(20 * EMU_PER_PT) and h > int(10 * EMU_PER_PT) and l >= -tol and t >= -tol and (l + w) <= (sw + tol) and (t + h) <= (sh + tol)


def _select_layout_for_slide(
    prs: Presentation,
    template_profile: dict[str, Any],
    desired_role: str,
    explicit_layout_partname: str | None = None,
    explicit_layout_name: str | None = None,
    explicit_global_idx: int | None = None,
    explicit_master_idx: int | None = None,
) -> tuple[Any, dict[str, Any], bool]:
    """Select layout unambiguously by `layout_partname` first, then `(master_idx, layout_name)`, then capacity-scored role."""
    all_layouts = template_profile["layouts"]

    if explicit_layout_partname:
        tp = explicit_layout_partname.strip()
        for li in all_layouts:
            if li.get("layout_partname") == tp:
                master = prs.slide_masters[li["master_idx"]]
                return master.slide_layouts[li["layout_idx"]], li, False

    if explicit_global_idx is not None and 0 <= explicit_global_idx < len(all_layouts):
        chosen = all_layouts[explicit_global_idx]
        master = prs.slide_masters[chosen["master_idx"]]
        return master.slide_layouts[chosen["layout_idx"]], chosen, False

    if explicit_layout_name:
        target_nl = explicit_layout_name.strip().lower()
        cands_by_name = [
            li for li in all_layouts
            if (li.get("name") or "").strip().lower() == target_nl
            and (explicit_master_idx is None or li["master_idx"] == explicit_master_idx)
        ]
        if cands_by_name:
            chosen = cands_by_name[0]
            master = prs.slide_masters[chosen["master_idx"]]
            return master.slide_layouts[chosen["layout_idx"]], chosen, False

    target_m = explicit_master_idx if explicit_master_idx is not None else 0
    primary_layouts = [li for li in all_layouts if li["master_idx"] == target_m and li["role"] != "vertical_special"]
    non_vert_all = [li for li in all_layouts if li["role"] != "vertical_special"] or all_layouts
    if not primary_layouts:
        primary_layouts = non_vert_all

    preference_chains: dict[str, list[str]] = {
        "cover": ["cover", "section_header", "title_and_content", "title_only"],
        "section_header": ["section_header", "cover", "title_only", "title_and_content"],
        "title_and_content": ["title_and_content", "two_column", "title_only", "blank"],
        "two_column": ["two_column", "comparison", "title_and_content", "title_only"],
        "figure_with_bullets": ["two_column", "picture_with_caption", "title_and_content", "title_only"],
        "figure_and_table": ["two_column", "title_and_content", "title_only"],
        "figure_focus": ["title_only", "title_and_content", "picture_focus", "blank"],
        "dual_figure": ["two_column", "comparison", "title_only", "title_and_content"],
        "table_with_bullets": ["title_and_content", "title_only", "two_column"],
        "table_focus": ["title_only", "title_and_content", "blank"],
    }
    chain = preference_chains.get(desired_role, ["title_and_content", "title_only", "blank"])

    chosen_meta = None
    used_fallback = False
    for rank, cand_role in enumerate(chain):
        for pool in (primary_layouts, non_vert_all):
            matching = [li for li in pool if li["role"] == cand_role]
            if matching:
                # Score matching layouts by usable safe_content_box area!
                chosen_meta = max(
                    matching,
                    key=lambda li: li["safe_content_box"]["width_emu"] * li["safe_content_box"]["height_emu"],
                )
                used_fallback = rank > 0 and desired_role not in {"figure_with_bullets", "table_with_bullets", "dual_figure", "figure_and_table"}
                break
        if chosen_meta is not None:
            break

    if chosen_meta is None:
        chosen_meta = primary_layouts[0]
        used_fallback = True

    master = prs.slide_masters[chosen_meta["master_idx"]]
    layout_obj = master.slide_layouts[chosen_meta["layout_idx"]]
    return layout_obj, chosen_meta, used_fallback


def _choose_body_font_size(
    bullets: list[dict[str, Any]],
    box_w_emu: int,
    box_h_emu: int,
) -> tuple[float, float, float, bool]:
    """Return `(l1_pt, l2_pt, required_h_pt, fits_at_chosen_size)` with positive fit verification."""
    box_w_pt = max(36.0, box_w_emu / EMU_PER_PT - 10.0)
    box_h_pt = max(20.0, box_h_emu / EMU_PER_PT - 6.0)

    def _measure(l1_pt: float) -> tuple[float, float]:
        l2_pt = max(14.0, l1_pt - 1.5)
        used_h = 0.0
        for idx, b in enumerate(bullets):
            lvl = int(b.get("level", 0))
            f_pt = l1_pt if lvl == 0 else l2_pt
            n_lines = estimate_wrapped_lines(b["text"], max(32.0, box_w_pt - lvl * 18.0), f_pt)
            used_h += n_lines * (f_pt * 1.24) + (5.0 if idx > 0 else 0.0)
        return l2_pt, used_h

    for l1_pt in BODY_FONT_LADDER_PT:
        l2_pt, used_h = _measure(l1_pt)
        if used_h <= box_h_pt:
            return l1_pt, l2_pt, round(used_h, 1), True

    floor_l1 = BODY_FONT_LADDER_PT[-1]
    floor_l2, floor_h = _measure(floor_l1)
    return floor_l1, floor_l2, round(floor_h, 1), (floor_h <= box_h_pt * 1.04)


def _choose_title_font_size(title: str, box_w_emu: int, box_h_emu: int, is_cover: bool) -> tuple[float, float, bool]:
    """Return `(title_pt, required_h_pt, fits)`."""
    ladder = COVER_TITLE_LADDER_PT if is_cover else TITLE_FONT_LADDER_PT
    w_pt = max(60.0, box_w_emu / EMU_PER_PT - 10.0)
    h_pt = max(22.0, box_h_emu / EMU_PER_PT - 4.0)
    max_lines_allowed = 3 if is_cover else 2
    for f_pt in ladder:
        lines = estimate_wrapped_lines(title, w_pt, f_pt)
        req_h = lines * (f_pt * 1.22)
        if lines <= max_lines_allowed and req_h <= h_pt:
            return f_pt, round(req_h, 1), True
    floor_pt = ladder[-1]
    lines_f = estimate_wrapped_lines(title, w_pt, floor_pt)
    req_f = lines_f * (floor_pt * 1.22)
    return floor_pt, round(req_f, 1), (req_f <= h_pt * 1.08)


def _populate_text_frame(
    tf,
    paragraphs_spec: list[dict[str, Any]],
    l1_pt: float,
    l2_pt: float,
    latin_font: str,
    ea_font: str,
    text_hex: str,
    scheme_key: str,
    align=PP_ALIGN.LEFT,
    bold_l1: bool = False,
    add_bullet_glyph_if_uninherited: bool = False,
    slide_part: Any = None,
) -> None:
    tf.clear()
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.NONE
    tf.margin_left = Pt(5)
    tf.margin_right = Pt(5)
    tf.margin_top = Pt(3)
    tf.margin_bottom = Pt(3)

    for idx, item in enumerate(paragraphs_spec):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        lvl = min(2, max(0, int(item.get("level", 0))))
        p.level = lvl
        p.alignment = align
        f_pt = l1_pt if lvl == 0 else l2_pt
        p.line_spacing = 1.20
        p.space_before = Pt(4.5 if idx > 0 else 0.0)
        p.space_after = Pt(1.5)

        raw_t = item["text"].strip()
        rich_runs = item.get("runs") if isinstance(item.get("runs"), list) else []
        rich_concat = " ".join("".join(str(r.get("text", "")) for r in rich_runs).strip().split())

        if rich_runs and rich_concat == raw_t:
            if add_bullet_glyph_if_uninherited and not raw_t.startswith(("•", "▪", "–", "-")):
                pre_run = p.add_run()
                pre_run.text = "• " if lvl == 0 else "  – "
                _set_run_openxml_style(pre_run, f_pt, False, latin_font, ea_font, text_hex, scheme_key)
            for r_meta in rich_runs:
                run = p.add_run()
                run.text = str(r_meta.get("text", ""))
                _set_run_openxml_style(
                    run,
                    size_pt=f_pt,
                    bold=(bold_l1 and lvl == 0) or bool(item.get("bold", False)) or bool(r_meta.get("bold", False)),
                    latin_font=latin_font,
                    ea_font=ea_font,
                    hex_color="#2563EB" if r_meta.get("hyperlink") else text_hex,
                    scheme_clr_key="" if r_meta.get("hyperlink") else scheme_key,
                    italic=bool(r_meta.get("italic", False)),
                    baseline=int(r_meta.get("baseline", 0) or 0),
                    hyperlink_url=r_meta.get("hyperlink"),
                    slide_part=slide_part,
                )
        else:
            if add_bullet_glyph_if_uninherited and not raw_t.startswith(("•", "▪", "–", "-")):
                raw_t = ("• " if lvl == 0 else "  – ") + raw_t
            run = p.add_run()
            run.text = raw_t
            _set_run_openxml_style(
                run,
                size_pt=f_pt,
                bold=(bold_l1 and lvl == 0) or bool(item.get("bold", False)),
                latin_font=latin_font,
                ea_font=ea_font,
                hex_color=text_hex,
                scheme_clr_key=scheme_key,
                slide_part=slide_part,
            )


def _place_aspect_locked_figure(
    slide,
    prs: Presentation,
    fig: dict[str, Any],
    box_l: int,
    box_t: int,
    box_w: int,
    box_h: int,
    slide_w: int,
    slide_h: int,
    latin_font: str,
    ea_font: str,
    caption_hex: str,
    caption_scheme_key: str,
    src_slide_lookup: dict[int, Any] | None = None,
    opc_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Place figure locking true cropped aspect ratio (`<0.1%` delta), preserving crops, rotations, and `svgBlip` via OPC."""
    img_path = Path(fig["embed_path"])
    with Image.open(img_path) as im:
        px_w, px_h = im.size

    crop = fig.get("crop") if isinstance(fig.get("crop"), dict) else {}
    cl_f = float(crop.get("left", 0.0) or 0.0)
    ct_f = float(crop.get("top", 0.0) or 0.0)
    cr_f = float(crop.get("right", 0.0) or 0.0)
    cb_f = float(crop.get("bottom", 0.0) or 0.0)
    vis_w = max(1.0, px_w * max(0.05, 1.0 - cl_f - cr_f))
    vis_h = max(1.0, px_h * max(0.05, 1.0 - ct_f - cb_f))
    true_ar = vis_w / vis_h

    cap_text = fig.get("formatted_caption") or fig.get("label") or ""
    cap_lines = estimate_wrapped_lines(cap_text, max(60.0, box_w / EMU_PER_PT), 11.0) if cap_text else 0
    cap_h = int(min(44, max(20, cap_lines * 14 + 4)) * EMU_PER_PT) if cap_text else 0
    avail_h = max(int(36 * EMU_PER_PT), box_h - cap_h - int(4 * EMU_PER_PT))
    avail_w = max(int(48 * EMU_PER_PT), box_w)

    scale = min(avail_w / vis_w, avail_h / vis_h)
    disp_w = max(int(24 * EMU_PER_PT), int(round(vis_w * scale)))
    disp_h = max(int(18 * EMU_PER_PT), int(round(vis_h * scale)))
    disp_l = box_l + (avail_w - disp_w) // 2
    disp_t = box_t + (avail_h - disp_h) // 2

    disp_l, disp_t, disp_w, disp_h = _clamp_box_to_canvas(disp_l, disp_t, disp_w, disp_h, slide_w, slide_h)
    scale2 = min(disp_w / vis_w, disp_h / vis_h)
    disp_w = max(1, int(round(vis_w * scale2)))
    disp_h = max(1, int(round(vis_h * scale2)))

    transplanted = False
    src_sld_no = fig.get("source_slide")
    src_shp_id = fig.get("source_shape_id")
    if (
        fig.get("transplant_via_opc")
        and src_slide_lookup
        and opc_state
        and src_sld_no in src_slide_lookup
        and src_shp_id is not None
    ):
        src_sld = src_slide_lookup[src_sld_no]
        src_shp = next((sh for sh in src_sld.shapes if int(getattr(sh, "shape_id", -1)) == int(src_shp_id)), None)
        if src_shp is not None:
            _transplant_source_shape(
                src_sld, src_shp, slide, prs, (disp_l, disp_t, disp_w, disp_h),
                opc_state["memo"], opc_state["uris"], opc_state["counter"],
            )
            transplanted = True

    if not transplanted:
        pic = slide.shapes.add_picture(str(img_path), Emu(disp_l), Emu(disp_t), Emu(disp_w), Emu(disp_h))
        if cl_f or ct_f or cr_f or cb_f:
            pic.crop_left, pic.crop_top, pic.crop_right, pic.crop_bottom = cl_f, ct_f, cr_f, cb_f
        if fig.get("rotation_deg"):
            pic.rotation = float(fig["rotation_deg"])

    out_ar = disp_w / max(1, disp_h)
    ar_delta = abs(out_ar - true_ar) / max(1e-6, true_ar)

    if cap_text and cap_h > 0:
        cap_top = min(slide_h - int(28 * EMU_PER_PT), disp_t + disp_h + int(3 * EMU_PER_PT))
        cl, ct, cw, ch = _clamp_box_to_canvas(box_l, cap_top, box_w, cap_h, slide_w, slide_h)
        cap_box = slide.shapes.add_textbox(Emu(cl), Emu(ct), Emu(cw), Emu(ch))
        cap_box.name = f"Caption_{fig.get('label', 'Figure')}"
        cap_tf = cap_box.text_frame
        cap_tf.clear()
        cap_tf.word_wrap = True
        cap_tf.auto_size = MSO_AUTO_SIZE.NONE
        cap_tf.margin_left, cap_tf.margin_right = Pt(2), Pt(2)
        cap_tf.margin_top, cap_tf.margin_bottom = Pt(1), Pt(1)
        cp = cap_tf.paragraphs[0]
        cp.alignment = PP_ALIGN.CENTER
        crun = cp.add_run()
        crun.text = cap_text
        _set_run_openxml_style(crun, 11.0, False, latin_font, ea_font, caption_hex, caption_scheme_key)

    eff_dpi_x = vis_w / max(0.1, disp_w / 914400.0)
    return {
        "object_id": fig.get("object_id"),
        "label": fig.get("label", ""),
        "source_figure_id": fig.get("source_figure_id", ""),
        "source_path": fig.get("source_path", str(img_path)),
        "embed_path": str(img_path),
        "transplanted_via_opc": transplanted,
        "px_size": [px_w, px_h],
        "box_emu": [disp_l, disp_t, disp_w, disp_h],
        "aspect_ratio_delta": round(ar_delta, 6),
        "effective_dpi": round(eff_dpi_x, 1),
    }


def _source_table_text(tbl_spec, source_slides):
    """Rebind styles to actual slide cells. Never use stale source text over an edit."""
    source=(source_slides or {}).get(tbl_spec.get("source_slide"))
    if source is None or not tbl_spec.get("transplant_via_opc"):
        return {},[]
    sid=tbl_spec.get("shape_id")
    match=next((obj for obj in source.shapes if obj.shape_id==sid and obj.has_table),None)
    if match is None:
        return {},[{"reason":"missing_source_table"}]
    rows=tbl_spec.get("rows") or []
    table=match.table
    if len(rows)!=len(table.rows) or any(len(row)!=len(table.columns) for row in rows):
        return {},[{"reason":"table_shape_changed"}]
    rich={}
    needs_review=[]
    compact=lambda text:" ".join(str(text).split())
    for r,row in enumerate(rows):
        for c,value in enumerate(row):
            cell=table.cell(r,c)
            if cell.is_spanned:
                continue
            paragraphs=_inspect_rich_runs(cell.text_frame,source.part)
            if not paragraphs:
                continue
            if not (len(paragraphs)>1 or any(p["has_rich_formatting"] or any(
                    run["bold"] for run in p["runs"]) for p in paragraphs)):
                continue
            replay=" ".join("".join(run["text"] for run in p["runs"]) for p in paragraphs)
            loc={"row":r+1,"column":c+1}
            if compact(value)!=compact(cell.text) or compact(replay)!=compact(value):
                needs_review.append({**loc,"reason":"edited_or_nonliteral_cell"})
                continue
            for p in paragraphs:
                for run in p["runs"]:
                    if run.get("hyperlink") and not run["hyperlink"].startswith(("https://","http://","mailto:")):
                        run["hyperlink"]=None
                        needs_review.append({**loc,"reason":"unsupported_link"})
            rich[(r,c)]=paragraphs
    return rich,needs_review


def _place_styled_table(
    slide,
    tbl_spec: dict[str, Any],
    box_l: int,
    box_t: int,
    box_w: int,
    box_h: int,
    slide_w: int,
    slide_h: int,
    latin_font: str,
    ea_font: str,
    accent_hex: str,
    text_hex: str,
    is_dark_bg: bool,
    source_slides=None,
) -> dict[str, Any]:
    """Render styled native PowerPoint table with bounded column widths and per-row wrapped height measurement."""
    rows_data = tbl_spec.get("rows", [])
    if not rows_data:
        return {"fits": True, "required_pt": 0.0, "available_pt": round(box_h / EMU_PER_PT, 1)}

    cell_text, cell_review = _source_table_text(tbl_spec,source_slides)
    n_rows = len(rows_data)
    n_cols = max(1, max(len(r) for r in rows_data))
    cap_text = tbl_spec.get("formatted_caption", "")
    cap_lines = estimate_wrapped_lines(cap_text, max(60.0, box_w / EMU_PER_PT), 11.5) if cap_text else 0
    cap_h = int(min(40, max(18, cap_lines * 14 + 4)) * EMU_PER_PT) if cap_text else 0

    if cap_text:
        cl, ct, cw, ch = _clamp_box_to_canvas(box_l, box_t, box_w, cap_h, slide_w, slide_h)
        cbox = slide.shapes.add_textbox(Emu(cl), Emu(ct), Emu(cw), Emu(ch))
        cbox.name = f"Caption_{tbl_spec.get('label', 'Table')}"
        ctf = cbox.text_frame
        ctf.word_wrap = True
        ctf.auto_size = MSO_AUTO_SIZE.NONE
        cp = ctf.paragraphs[0]
        cp.alignment = PP_ALIGN.LEFT
        cr = cp.add_run()
        cr.text = cap_text
        _set_run_openxml_style(cr, 11.5, True, latin_font, ea_font, text_hex, "")

    tbl_top = box_t + cap_h + int(2 * EMU_PER_PT)
    avail_h = max(int(36 * EMU_PER_PT), box_h - cap_h - int(4 * EMU_PER_PT))
    tl, tt, tw, _ = _clamp_box_to_canvas(box_l, tbl_top, box_w, avail_h, slide_w, slide_h)
    avail_h = max(int(30 * EMU_PER_PT), min(avail_h, slide_h - tt - int(26 * EMU_PER_PT)))

    # Compute bounded column widths summing strictly to `tw` (never overflowing `tw`!)
    col_ratios = tbl_spec.get("col_ratios", [])
    if isinstance(col_ratios, list) and len(col_ratios) == n_cols and sum(col_ratios) > 0:
        r_sum = sum(col_ratios)
        raw_col_w = [max(1, int(round(tw * (rv / r_sum)))) for rv in col_ratios]
    else:
        # Weight columns by 90th-percentile text width with bounded floor
        col_weights = []
        for ci in range(n_cols):
            max_ch = max((len(str(rows_data[ri][ci])) if ci < len(rows_data[ri]) else 1) for ri in range(n_rows))
            col_weights.append(max(4.0, min(28.0, float(max_ch))))
        w_sum = sum(col_weights)
        raw_col_w = [max(1, int(round(tw * (cw_i / w_sum)))) for cw_i in col_weights]
    diff_w = tw - sum(raw_col_w)
    raw_col_w[-1] = max(1, raw_col_w[-1] + diff_w)

    # Map merge spans so spanned cells measure wrapped lines across their full merged width
    merge_span_map: dict[tuple[int, int], tuple[int, int]] = {}
    spanned_coords: set[tuple[int, int]] = set()
    for mg in tbl_spec.get("merges", []):
        r0, c0 = int(mg.get("row", 0)), int(mg.get("col", 0))
        rs, cs = int(mg.get("row_span", 1)), int(mg.get("col_span", 1))
        merge_span_map[(r0, c0)] = (rs, cs)
        for rr in range(r0, min(n_rows, r0 + rs)):
            for cc in range(c0, min(n_cols, c0 + cs)):
                if (rr, cc) != (r0, c0):
                    spanned_coords.add((rr, cc))

    cell_pt = 13.5 if (n_rows <= 5 and n_cols <= 5) else 12.0
    row_req_emu: list[int] = []
    for r_i in range(n_rows):
        max_lines_r = 1
        row_vals = rows_data[r_i]
        for c_i in range(n_cols):
            if (r_i, c_i) in spanned_coords:
                continue
            val = str(row_vals[c_i]) if c_i < len(row_vals) else ""
            if not val:
                continue
            rs, cs = merge_span_map.get((r_i, c_i), (1, 1))
            span_w_emu = sum(raw_col_w[c_i:min(n_cols, c_i + cs)])
            span_w_pt = max(24.0, span_w_emu / EMU_PER_PT - 8.0)
            paragraphs=cell_text.get((r_i,c_i))
            lines_c=(sum(max(1,estimate_wrapped_lines(p["text"],span_w_pt,cell_pt)) for p in paragraphs)
                     if paragraphs else estimate_wrapped_lines(val, span_w_pt, cell_pt))
            lines_per_row = int((lines_c + rs - 1) // max(1, rs))
            max_lines_r = max(max_lines_r, lines_per_row)
        req_row_pt = max_lines_r * (cell_pt * 1.22) + 6.0
        row_req_emu.append(int(round(req_row_pt * EMU_PER_PT)))

    total_req_emu = sum(row_req_emu)
    fits = total_req_emu <= int(avail_h * 1.05)
    actual_h = min(avail_h, max(int(24 * EMU_PER_PT), total_req_emu))

    t_shape = slide.shapes.add_table(n_rows, n_cols, Emu(tl), Emu(tt), Emu(tw), Emu(actual_h))
    table = t_shape.table
    for ci, cw_emu in enumerate(raw_col_w):
        table.columns[ci].width = Emu(cw_emu)

    scale_rh = (actual_h / max(1, total_req_emu)) if total_req_emu > actual_h else 1.0
    for ri, r_emu in enumerate(row_req_emu):
        table.rows[ri].height = Emu(max(int(14 * EMU_PER_PT), int(round(r_emu * scale_rh))))

    for (r0, c0), (rs, cs) in merge_span_map.items():
        r1, c1 = min(n_rows - 1, r0 + rs - 1), min(n_cols - 1, c0 + cs - 1)
        if 0 <= r0 <= r1 < n_rows and 0 <= c0 <= c1 < n_cols and (r1 > r0 or c1 > c0):
            try:
                table.cell(r0, c0).merge(table.cell(r1, c1))
            except Exception:
                pass

    hdr_rgb = hex_to_rgb(accent_hex)
    hdr_fg = "#FFFFFF" if wcag_contrast_ratio("#FFFFFF", accent_hex) >= 3.5 else "#111827"
    even_rgb = (30, 41, 59) if is_dark_bg else (243, 244, 246)
    odd_rgb = (15, 23, 42) if is_dark_bg else (255, 255, 255)

    for r_i in range(n_rows):
        row_vals = rows_data[r_i]
        for c_i in range(n_cols):
            cell = table.cell(r_i, c_i)
            if getattr(cell, "is_spanned", False):
                continue
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.fill.solid()
            if r_i == 0:
                cell.fill.fore_color.rgb = RGBColor(*hdr_rgb)
            else:
                cell.fill.fore_color.rgb = RGBColor(*(even_rgb if r_i % 2 == 0 else odd_rgb))
            val = str(row_vals[c_i]) if c_i < len(row_vals) else ""
            tf = cell.text_frame
            tf.clear()
            tf.word_wrap = True
            tf.margin_left, tf.margin_right = Pt(4), Pt(4)
            tf.margin_top, tf.margin_bottom = Pt(2), Pt(2)
            paras=cell_text.get((r_i,c_i)) or [{"runs":[{"text":val}]}]
            for pidx,para in enumerate(paras):
                p=tf.paragraphs[0] if pidx==0 else tf.add_paragraph()
                p.alignment=PP_ALIGN.CENTER if c_i>0 else PP_ALIGN.LEFT
                p.space_before=p.space_after=Pt(0)
                p.line_spacing=1.0
                for style in para["runs"]:
                    run=p.add_run()
                    run.text=style["text"]
                    link=style.get("hyperlink")
                    _set_run_openxml_style(run,cell_pt,r_i==0 or bool(style.get("bold")),latin_font,
                        ea_font,hdr_fg if r_i==0 else text_hex,"",italic=bool(style.get("italic")),
                        baseline=int(style.get("baseline",0)),hyperlink_url=link,slide_part=slide.part)
                    if link:
                        run.font.underline=True

    return {
        "fits": fits,
        "source_cell_styles":{"source_object":tbl_spec.get("object_id"),
            "cells_preserved":[[r+1,c+1] for r,c in cell_text],"manual_review":cell_review},
        "required_pt": round(total_req_emu / EMU_PER_PT, 1),
        "available_pt": round(avail_h / EMU_PER_PT, 1),
    }


def _place_authored_chart(
    slide,
    chart_spec: dict[str, Any],
    box_l: int,
    box_t: int,
    box_w: int,
    box_h: int,
    slide_w: int,
    slide_h: int,
    latin_font: str,
    accent_hex: str,
    text_hex: str,
) -> dict[str, Any]:
    """Construct a brand-new editable native PowerPoint chart (Category or XY Scatter) from authored data."""
    cl, ct, cw, ch = _clamp_box_to_canvas(box_l, box_t, box_w, box_h, slide_w, slide_h)
    series_list = chart_spec.get("series") or []
    is_xy = any(isinstance(s.get("x_values"), list) and len(s["x_values"]) == len(s.get("values", [])) and all(isinstance(x, (int, float)) for x in s["x_values"]) for s in series_list if s.get("values"))

    if is_xy:
        xy_data = XyChartData()
        for s_item in series_list:
            xs = s_item.get("x_values", [])
            ys = s_item.get("values", [])
            ser = xy_data.add_series(str(s_item.get("name", "Series")))
            for xv, yv in zip(xs, ys):
                if xv is not None and yv is not None:
                    ser.add_data_point(float(xv), float(yv))
        g_frame = slide.shapes.add_chart(XL_CHART_TYPE.XY_SCATTER_LINES_NO_MARKERS, Emu(cl), Emu(ct), Emu(cw), Emu(ch), xy_data)
    else:
        c_data = CategoryChartData()
        cats = chart_spec.get("categories") or [f"Item {i+1}" for i in range(max(1, len((series_list or [{}])[0].get("values", [1]))))]
        c_data.categories = [str(c) for c in cats]
        for s_item in series_list:
            vals = [None if v is None else float(v) for v in s_item.get("values", [])]
            if vals:
                c_data.add_series(str(s_item.get("name", "Series")), tuple(vals))
        allowed_types = {
            int(XL_CHART_TYPE.COLUMN_CLUSTERED): XL_CHART_TYPE.COLUMN_CLUSTERED,
            int(XL_CHART_TYPE.COLUMN_STACKED): XL_CHART_TYPE.COLUMN_STACKED,
            int(XL_CHART_TYPE.BAR_CLUSTERED): XL_CHART_TYPE.BAR_CLUSTERED,
            int(XL_CHART_TYPE.LINE): XL_CHART_TYPE.LINE,
            int(XL_CHART_TYPE.LINE_MARKERS): XL_CHART_TYPE.LINE_MARKERS,
            int(XL_CHART_TYPE.PIE): XL_CHART_TYPE.PIE,
            int(XL_CHART_TYPE.AREA): XL_CHART_TYPE.AREA,
        }
        xl_type = allowed_types.get(int(chart_spec.get("chart_type_id", 51)), XL_CHART_TYPE.COLUMN_CLUSTERED)
        g_frame = slide.shapes.add_chart(xl_type, Emu(cl), Emu(ct), Emu(cw), Emu(ch), c_data)

    chart = g_frame.chart
    if chart_spec.get("title"):
        chart.has_title = True
        tf = chart.chart_title.text_frame
        tf.text = str(chart_spec["title"])
        for p in tf.paragraphs:
            p.font.size = Pt(14)
            p.font.bold = True
            p.font.name = latin_font
            p.font.color.rgb = RGBColor(*hex_to_rgb(text_hex))
    chart.has_legend = len(series_list) > 1
    return {"title": chart_spec.get("title", ""), "transplanted_via_opc": False, "series_count": len(series_list), "box_emu": [cl, ct, cw, ch]}


def _populate_slidenum_field(
    tf,
    slide_idx: int,
    latin_font: str,
    ea_font: str,
    text_hex: str,
    scheme_key: str,
    align=PP_ALIGN.RIGHT,
) -> None:
    tf.clear()
    tf.word_wrap = False
    tf.auto_size = MSO_AUTO_SIZE.NONE
    p = tf.paragraphs[0]
    p.alignment = align
    fld = OxmlElement("a:fld")
    fld.set("id", "{B6F15528-F159-4107-8D52-2B0A23F3F5E4}")
    fld.set("type", "slidenum")
    r_pr = OxmlElement("a:rPr")
    r_pr.set("lang", "en-US")
    r_pr.set("sz", "1050")
    solid = OxmlElement("a:solidFill")
    if scheme_key:
        sch = OxmlElement("a:schemeClr")
        sch.set("val", scheme_key)
        solid.append(sch)
    else:
        r, g, b = hex_to_rgb(text_hex)
        srgb = OxmlElement("a:srgbClr")
        srgb.set("val", f"{r:02X}{g:02X}{b:02X}")
        solid.append(srgb)
    r_pr.append(solid)
    lat = OxmlElement("a:latin")
    lat.set("typeface", latin_font)
    ea = OxmlElement("a:ea")
    ea.set("typeface", ea_font)
    r_pr.append(lat)
    r_pr.append(ea)
    t_el = OxmlElement("a:t")
    t_el.text = str(slide_idx)
    fld.append(r_pr)
    fld.append(t_el)
    p._p.append(fld)


def _attach_footer_and_slide_number(
    slide,
    layout,
    layout_meta: dict[str, Any],
    slide_idx: int,
    footer_text: str,
    slide_w: int,
    slide_h: int,
    footer_top_guard: int,
    latin_font: str,
    ea_font: str,
    text_hex: str,
    scheme_key: str,
    deviations: list[dict[str, Any]],
) -> dict[str, Any]:
    """Clone `FOOTER`/`SLIDE_NUMBER` preserving valid inherited geometry WITHOUT local `<a:xfrm>` overrides!"""
    populated_ids: set[int] = set()
    modes: dict[str, Any] = {"footer": "none", "slide_number": "none"}

    safe_box = layout_meta["safe_content_box"]
    strip_h = int(18 * EMU_PER_PT)
    strip_top = min(slide_h - strip_h - int(5 * EMU_PER_PT), max(footer_top_guard + int(2 * EMU_PER_PT), slide_h - int(25 * EMU_PER_PT)))
    ftr_left = safe_box["left_emu"]
    ftr_width = int(safe_box["width_emu"] * 0.68)
    num_width = int(slide_w * 0.12)
    num_left = safe_box["left_emu"] + safe_box["width_emu"] - num_width

    master = layout.slide_master
    layout_ftr = next((p for p in layout.placeholders if int(p.placeholder_format.type) == 15), None)
    ftr_from_master = False
    if layout_ftr is None:
        layout_ftr = next((p for p in master.placeholders if int(p.placeholder_format.type) == 15), None)
        ftr_from_master = layout_ftr is not None

    layout_num = next((p for p in layout.placeholders if int(p.placeholder_format.type) == 13), None)
    num_from_master = False
    if layout_num is None:
        layout_num = next((p for p in master.placeholders if int(p.placeholder_format.type) == 13), None)
        num_from_master = layout_num is not None

    eff_num_box: tuple[int, int, int, int] | None = None
    if layout_num is not None:
        inh_nl, inh_nt, inh_nw, inh_nh = resolve_placeholder_bbox(layout_num, None if num_from_master else layout, master, slide_w, slide_h)
        cloned_n = copy.deepcopy(layout_num._element)
        _scrub_rel_attrs(cloned_n)
        new_num_id = _next_unique_shape_id(slide)
        c_nv_n = cloned_n.find(".//" + qn("p:cNvPr"))
        if c_nv_n is not None:
            c_nv_n.set("id", str(new_num_id))
        _insert_shape_before_extlst(slide.shapes._spTree, cloned_n)
        n_obj = next((p for p in slide.placeholders if p.shape_id == new_num_id), None)
        if n_obj is not None:
            center_x = inh_nl + inh_nw // 2
            if abs(center_x - slide_w // 2) <= int(slide_w * 0.12):
                num_align = PP_ALIGN.CENTER
            elif center_x < int(slide_w * 0.35):
                num_align = PP_ALIGN.LEFT
            else:
                num_align = PP_ALIGN.RIGHT
            if _is_box_in_canvas(inh_nl, inh_nt, inh_nw, inh_nh, slide_w, slide_h) and inh_nt >= footer_top_guard - int(4 * EMU_PER_PT):
                eff_num_box = (inh_nl, inh_nt, inh_nw, inh_nh)
            else:
                n_obj.left, n_obj.top, n_obj.width, n_obj.height = Emu(num_left), Emu(strip_top), Emu(num_width), Emu(strip_h)
                eff_num_box = (num_left, strip_top, num_width, strip_h)
                num_align = PP_ALIGN.RIGHT
            _populate_slidenum_field(n_obj.text_frame, slide_idx, latin_font, ea_font, text_hex, scheme_key, align=num_align)
            populated_ids.add(n_obj.shape_id)
            modes["slide_number"] = "inherited_placeholder_cloned"

    inh_ftr_box = None
    if layout_ftr is not None:
        inh_l, inh_t, inh_w, inh_h = resolve_placeholder_bbox(layout_ftr, None if ftr_from_master else layout, master, slide_w, slide_h)
        inh_ftr_box = (inh_l, inh_t, inh_w, inh_h)
        cloned = copy.deepcopy(layout_ftr._element)
        _scrub_rel_attrs(cloned)
        new_ftr_id = _next_unique_shape_id(slide)
        c_nv = cloned.find(".//" + qn("p:cNvPr"))
        if c_nv is not None:
            c_nv.set("id", str(new_ftr_id))
        _insert_shape_before_extlst(slide.shapes._spTree, cloned)
        ph_obj = next((p for p in slide.placeholders if p.shape_id == new_ftr_id), None)
        if ph_obj is not None:
            overlaps_num = False
            if eff_num_box is not None:
                nl_b, nt_b, nw_b, nh_b = eff_num_box
                ix_w = max(0, min(inh_l + inh_w, nl_b + nw_b) - max(inh_l, nl_b))
                iy_h = max(0, min(inh_t + inh_h, nt_b + nh_b) - max(inh_t, nt_b))
                if ix_w * iy_h > 0:
                    overlaps_num = True
            valid_inh_ftr = (
                _is_box_in_canvas(inh_l, inh_t, inh_w, inh_h, slide_w, slide_h)
                and inh_t >= footer_top_guard - int(4 * EMU_PER_PT)
                and inh_l >= safe_box["left_emu"] - int(6 * EMU_PER_PT)
                and not overlaps_num
            )
            if not valid_inh_ftr:
                adj_fl, adj_ft, adj_fw, adj_fh = ftr_left, strip_top, ftr_width, strip_h
                if eff_num_box is not None:
                    nl_b, nt_b, nw_b, nh_b = eff_num_box
                    adj_ft = max(footer_top_guard + int(2 * EMU_PER_PT), min(slide_h - strip_h - int(4 * EMU_PER_PT), nt_b))
                    left_room = nl_b - int(10 * EMU_PER_PT) - safe_box["left_emu"]
                    right_start = nl_b + nw_b + int(10 * EMU_PER_PT)
                    right_room = (safe_box["left_emu"] + safe_box["width_emu"]) - right_start
                    if left_room >= right_room and left_room >= int(72 * EMU_PER_PT):
                        adj_fl = safe_box["left_emu"]
                        adj_fw = left_room
                    elif right_room >= int(72 * EMU_PER_PT):
                        adj_fl = right_start
                        adj_fw = right_room
                ph_obj.left, ph_obj.top, ph_obj.width, ph_obj.height = Emu(adj_fl), Emu(adj_ft), Emu(adj_fw), Emu(adj_fh)
                inh_ftr_box = (adj_fl, adj_ft, adj_fw, adj_fh)
            _populate_text_frame(
                ph_obj.text_frame,
                [{"text": footer_text, "level": 0}],
                10.5, 10.5, latin_font, ea_font, text_hex, scheme_key, align=PP_ALIGN.LEFT,
            )
            populated_ids.add(ph_obj.shape_id)
            modes["footer"] = "inherited_placeholder_cloned"

    if modes["footer"] == "none" and eff_num_box is not None:
        nl_b, _, nw_b, _ = eff_num_box
        left_room = nl_b - int(10 * EMU_PER_PT) - safe_box["left_emu"]
        right_start = nl_b + nw_b + int(10 * EMU_PER_PT)
        right_room = (safe_box["left_emu"] + safe_box["width_emu"]) - right_start
        if left_room >= right_room and left_room >= int(72 * EMU_PER_PT):
            ftr_left = safe_box["left_emu"]
            ftr_width = left_room
        elif right_room >= int(72 * EMU_PER_PT):
            ftr_left = right_start
            ftr_width = right_room

    if modes["footer"] == "none":
        fbox = slide.shapes.add_textbox(Emu(ftr_left), Emu(strip_top), Emu(ftr_width), Emu(strip_h))
        fbox.name = "FooterSlot"
        _populate_text_frame(
            fbox.text_frame,
            [{"text": footer_text, "level": 0}],
            10.5, 10.5, latin_font, ea_font, text_hex, scheme_key, align=PP_ALIGN.LEFT,
        )
        modes["footer"] = "synthesized_bottom_slot"
        deviations.append({
            "slide": slide_idx,
            "type": "missing_footer_placeholder_fallback",
            "detail": f"Layout '{layout.name}' lacked FOOTER placeholder; synthesized obstacle-clear bottom slot.",
        })

    if modes["slide_number"] == "none":
        if inh_ftr_box and (inh_ftr_box[0] + inh_ftr_box[2]) > num_left:
            num_left = max(ftr_left + ftr_width + int(8 * EMU_PER_PT), num_left)
        nbox = slide.shapes.add_textbox(Emu(num_left), Emu(strip_top), Emu(num_width), Emu(strip_h))
        nbox.name = "SlideNumberSlot"
        _populate_slidenum_field(nbox.text_frame, slide_idx, latin_font, ea_font, text_hex, scheme_key, align=PP_ALIGN.RIGHT)
        modes["slide_number"] = "synthesized_bottom_slot"
        deviations.append({
            "slide": slide_idx,
            "type": "missing_slide_number_placeholder_fallback",
            "detail": f"Layout '{layout.name}' lacked SLIDE_NUMBER placeholder; synthesized bottom-right field.",
        })

    modes["_populated_shape_ids"] = populated_ids
    return modes


def adapt_presentation_to_template(
    slide_plan: dict[str, Any],
    template_profile: dict[str, Any],
    output_pptx_path: Path,
    starting_deck_pptx: Path | None = None,
) -> dict[str, Any]:
    """Instantiate all planned slides inside `Presentation(target_template_pptx)` with transitive OPC cloning."""
    tpl_path = Path(template_profile["template_path"])
    prs = Presentation(str(tpl_path))
    removed_samples = _clear_existing_slides(prs)
    removed_demo_shapes = _scrub_inherited_demo_shapes(prs)

    src_prs = Presentation(str(starting_deck_pptx)) if (starting_deck_pptx and starting_deck_pptx.is_file()) else None
    src_slide_lookup: dict[int, Any] = {}
    if src_prs is not None:
        for s_i, s_obj in enumerate(src_prs.slides, start=1):
            src_slide_lookup[s_i] = s_obj

    opc_state: dict[str, Any] = {
        "memo": {},
        "uris": _existing_pack_uris(prs.part.package),
        "counter": [0],
    }

    sw = int(prs.slide_width)
    sh = int(prs.slide_height)

    slides_spec = slide_plan.get("slides", [])
    deviations: list[dict[str, Any]] = []
    fit_failures: list[dict[str, Any]] = []
    slide_records: list[dict[str, Any]] = []

    canonical_title_left = int(sw * 0.055)
    canonical_title_top = int(sh * 0.045)
    canonical_title_w = int(sw * 0.89)
    canonical_title_h = int(sh * 0.125)
    for li in template_profile["layouts"]:
        if li["master_idx"] == 0 and li["role"] in {"title_and_content", "two_column", "title_only"}:
            t_ph = next((p for p in li["placeholders"] if p["ph_type"] in {"TITLE", "CENTER_TITLE"}), None)
            if t_ph and t_ph["width_emu"] >= int(sw * 0.45) and 0 <= t_ph["top_emu"] <= int(sh * 0.20):
                canonical_title_left = max(int(sw * 0.03), t_ph["left_emu"])
                canonical_title_top = max(int(sh * 0.02), t_ph["top_emu"])
                canonical_title_w = min(sw - canonical_title_left - int(sw * 0.03), t_ph["width_emu"])
                canonical_title_h = min(int(sh * 0.16), max(int(40 * EMU_PER_PT), t_ph["height_emu"]))
                break

    for idx, s_spec in enumerate(slides_spec, start=1):
        desired_role = s_spec.get("layout_role", "title_and_content")
        layout_obj, layout_meta, used_layout_fb = _select_layout_for_slide(
            prs,
            template_profile,
            desired_role,
            explicit_layout_partname=s_spec.get("target_layout_partname"),
            explicit_layout_name=s_spec.get("target_layout_name"),
            explicit_global_idx=s_spec.get("target_layout_idx"),
            explicit_master_idx=s_spec.get("target_master_idx"),
        )

        # Deterministic pre-placement capacity repair: if dense table/bullets won't fit on a small-box layout
        # and no explicit layout was pinned, switch to the highest-capacity title_only/content layout on the same master!
        if not s_spec.get("target_layout_partname") and not s_spec.get("target_layout_name") and desired_role != "cover":
            prelim_safe = layout_meta["safe_content_box"]
            if s_spec.get("bullets") and not s_spec.get("figures") and not s_spec.get("tables") and not s_spec.get("charts"):
                _, _, _, prelim_fits = _choose_body_font_size(s_spec["bullets"], prelim_safe["width_emu"], prelim_safe["height_emu"])
                if not prelim_fits:
                    same_m_cands = [
                        li for li in template_profile["layouts"]
                        if li["master_idx"] == layout_meta["master_idx"] and li["role"] in {"title_and_content", "title_only"}
                    ]
                    best_cap = max(same_m_cands, key=lambda li: li["safe_content_box"]["width_emu"] * li["safe_content_box"]["height_emu"], default=layout_meta)
                    if best_cap["layout_partname"] != layout_meta["layout_partname"]:
                        layout_meta = best_cap
                        layout_obj = prs.slide_masters[layout_meta["master_idx"]].slide_layouts[layout_meta["layout_idx"]]
                        deviations.append({
                            "slide": idx,
                            "type": "layout_upgraded_for_text_fit",
                            "detail": f"Switched to higher-capacity layout '{layout_meta['name']}' ({layout_meta['layout_partname']}) to avoid text overflow.",
                        })

        cur_master_meta = template_profile["masters"][layout_meta["master_idx"]]
        cur_fonts = cur_master_meta["resolved_fonts"]
        maj_lat, min_lat = cur_fonts["major_latin"], cur_fonts["minor_latin"]
        maj_ea, min_ea = cur_fonts["major_ea"], cur_fonts["minor_ea"]

        if used_layout_fb:
            deviations.append({
                "slide": idx,
                "type": "layout_role_fallback",
                "detail": f"Requested role '{desired_role}' mapped to layout '{layout_meta['name']}' ({layout_meta['layout_partname']}).",
            })

        slide = prs.slides.add_slide(layout_obj)
        bg_hex = layout_meta.get("effective_bg_hex") or cur_master_meta["effective_bg_hex"]
        is_dark = layout_meta.get("is_dark_layout", cur_master_meta["is_dark_theme"])
        tx_hex = layout_meta.get("primary_text_hex") or cur_master_meta["primary_text_hex"]
        tx_scheme = layout_meta.get("primary_text_scheme_key") if "primary_text_scheme_key" in layout_meta else cur_master_meta["primary_text_scheme_key"]
        if wcag_contrast_ratio(tx_hex, bg_hex) < 4.5:
            tx_hex = "#F9FAFB" if is_dark else "#111827"
            tx_scheme = ""
        accent_hex = cur_master_meta["accent_hex"]
        accent_scheme = cur_master_meta["accent_scheme_key"]
        if wcag_contrast_ratio(accent_hex, bg_hex) < 3.0:
            accent_hex = tx_hex
            accent_scheme = tx_scheme
        accent_text_hex = accent_hex
        accent_text_scheme = accent_scheme
        if wcag_contrast_ratio(accent_text_hex, bg_hex) < 4.5:
            accent_text_hex = tx_hex
            accent_text_scheme = tx_scheme

        populated_ph_ids: set[int] = set()
        bound_ph_indices: list[dict[str, Any]] = []
        title_phs = [p for p in slide.placeholders if int(p.placeholder_format.type) in {1, 3}]
        sub_phs = [p for p in slide.placeholders if int(p.placeholder_format.type) == 4]
        body_phs = sorted(
            [p for p in slide.placeholders if int(p.placeholder_format.type) in {2, 7}],
            key=lambda p: (
                resolve_placeholder_bbox(p, layout_obj, layout_obj.slide_master, sw, sh)[0],
                resolve_placeholder_bbox(p, layout_obj, layout_obj.slide_master, sw, sh)[1],
                int(p.placeholder_format.idx),
            ),
        )

        is_cover = (s_spec.get("section_role") == "cover" and desired_role == "cover")
        safe = dict(layout_meta["safe_content_box"])
        safe_l, safe_t, safe_w, safe_h = safe["left_emu"], safe["top_emu"], safe["width_emu"], safe["height_emu"]

        # 1. Populate Title preserving valid inherited placeholder geometry
        title_text = s_spec.get("title", "").strip()
        title_paras = s_spec.get("title_runs") if (s_spec.get("title_runs") and " ".join(p["text"] for p in s_spec["title_runs"]) == title_text) else [{"text": title_text, "level": 0, "bold": True}]
        if title_phs:
            tph = title_phs[0]
            inh_tl, inh_tt, inh_tw, inh_th = resolve_placeholder_bbox(tph, layout_obj, layout_obj.slide_master, sw, sh)
            if not is_cover:
                if _is_box_in_canvas(inh_tl, inh_tt, inh_tw, inh_th, sw, sh) and inh_tw >= int(sw * 0.40) and inh_tt <= int(sh * 0.22):
                    tl, tt, tw, th = inh_tl, inh_tt, inh_tw, inh_th
                else:
                    tl, tt, tw, th = _clamp_box_to_canvas(canonical_title_left, canonical_title_top, canonical_title_w, canonical_title_h, sw, sh)
                    tph.left, tph.top, tph.width, tph.height = Emu(tl), Emu(tt), Emu(tw), Emu(th)
                    deviations.append({
                        "slide": idx,
                        "type": "title_placeholder_clamped",
                        "detail": f"Clamped out-of-range TITLE placeholder idx={int(tph.placeholder_format.idx)} into safe top zone.",
                    })
                safe_t = max(safe_t, tt + th + int(8 * EMU_PER_PT))
                safe_h = max(int(sh * 0.36), min(safe_t + safe_h, int(sh * 0.90)) - safe_t)
            else:
                tl, tt, tw, th = inh_tl, inh_tt, inh_tw, inh_th
                if not _is_box_in_canvas(inh_tl, inh_tt, inh_tw, inh_th, sw, sh):
                    tl, tt, tw, th = _clamp_box_to_canvas(max(int(sw * 0.08), safe_l), int(sh * 0.26), min(int(sw * 0.84), safe_w), int(sh * 0.26), sw, sh)
                    tph.left, tph.top, tph.width, tph.height = Emu(tl), Emu(tt), Emu(tw), Emu(th)
                elif inh_tl < safe_l - int(4 * EMU_PER_PT) or (inh_tl + inh_tw) > (safe_l + safe_w + int(4 * EMU_PER_PT)):
                    tl = max(inh_tl, safe_l)
                    tw = max(int(sw * 0.40), min(inh_tw, safe_l + safe_w - tl))
                    tph.left, tph.top, tph.width, tph.height = Emu(tl), Emu(tt), Emu(tw), Emu(th)
            t_pt, t_req_pt, t_fits = _choose_title_font_size(title_text, tw, th, is_cover=is_cover)
            if not t_fits:
                fit_failures.append({"slide": idx, "object": "title", "required_pt": t_req_pt, "available_pt": round(th / EMU_PER_PT, 1)})
            _populate_text_frame(
                tph.text_frame, title_paras, t_pt, t_pt, maj_lat, maj_ea, tx_hex, tx_scheme,
                align=PP_ALIGN.CENTER if (is_cover and int(tph.placeholder_format.type) == 3) else PP_ALIGN.LEFT,
                bold_l1=True, slide_part=slide.part,
            )
            populated_ph_ids.add(tph.shape_id)
            bound_ph_indices.append({"idx": int(tph.placeholder_format.idx), "role": "TITLE"})
            title_mode = "inherited_placeholder"
        else:
            tl, tt, tw, th = (
                (int(sw * 0.08), int(sh * 0.28), int(sw * 0.84), int(sh * 0.24))
                if is_cover else
                _clamp_box_to_canvas(safe_l, canonical_title_top, safe_w, canonical_title_h, sw, sh)
            )
            tbox = slide.shapes.add_textbox(Emu(tl), Emu(tt), Emu(tw), Emu(th))
            tbox.name = "SynthesizedTitleSlot"
            t_pt, t_req_pt, t_fits = _choose_title_font_size(title_text, tw, th, is_cover=is_cover)
            if not t_fits:
                fit_failures.append({"slide": idx, "object": "title", "required_pt": t_req_pt, "available_pt": round(th / EMU_PER_PT, 1)})
            _populate_text_frame(
                tbox.text_frame, title_paras, t_pt, t_pt, maj_lat, maj_ea, tx_hex, tx_scheme,
                align=PP_ALIGN.CENTER if is_cover else PP_ALIGN.LEFT,
                bold_l1=True, slide_part=slide.part,
            )
            title_mode = "synthesized_title_slot"
            deviations.append({
                "slide": idx,
                "type": "missing_title_placeholder_fallback",
                "detail": f"Layout '{layout_meta['name']}' lacked TITLE placeholder; synthesized aligned title box.",
            })
            if not is_cover:
                safe_t = max(safe_t, tt + th + int(8 * EMU_PER_PT))
                safe_h = max(int(sh * 0.36), int(sh * 0.90) - safe_t)

        # 2. Render Non-Cover Subtitle (if present!) so non-cover subtitles are NEVER dropped!
        embedded_figs_meta: list[dict[str, Any]] = []
        embedded_charts_meta: list[dict[str, Any]] = []
        table_style_records=[]
        embedded_groups_count = 0
        embedded_smartart_count = 0
        body_font_recorded = None

        if not is_cover and s_spec.get("subtitle", "").strip():
            sub_nc_txt = s_spec["subtitle"].strip()
            sub_nc_paras = s_spec.get("subtitle_runs") if (s_spec.get("subtitle_runs") and " ".join(p["text"] for p in s_spec["subtitle_runs"]) == sub_nc_txt) else [{"text": sub_nc_txt, "level": 0}]
            if sub_phs:
                sph = sub_phs[0]
                isl, ist, isw, ish = resolve_placeholder_bbox(sph, layout_obj, layout_obj.slide_master, sw, sh)
                if _is_box_in_canvas(isl, ist, isw, ish, sw, sh) and ist < int(sh * 0.32) and isl >= safe_l - int(4 * EMU_PER_PT):
                    _populate_text_frame(sph.text_frame, sub_nc_paras, 15.0, 14.5, min_lat, min_ea, accent_text_hex, accent_text_scheme, slide_part=slide.part)
                    populated_ph_ids.add(sph.shape_id)
                    bound_ph_indices.append({"idx": int(sph.placeholder_format.idx), "role": "SUBTITLE"})
                    safe_t = max(safe_t, ist + ish + int(6 * EMU_PER_PT))
                    safe_h = max(int(sh * 0.32), int(sh * 0.90) - safe_t)
                else:
                    sub_h = int(24 * EMU_PER_PT)
                    sl, st, s_w, s_h = _clamp_box_to_canvas(safe_l, safe_t, safe_w, sub_h, sw, sh)
                    sph.left, sph.top, sph.width, sph.height = Emu(sl), Emu(st), Emu(s_w), Emu(s_h)
                    _populate_text_frame(sph.text_frame, sub_nc_paras, 15.0, 14.5, min_lat, min_ea, accent_text_hex, accent_text_scheme, slide_part=slide.part)
                    populated_ph_ids.add(sph.shape_id)
                    bound_ph_indices.append({"idx": int(sph.placeholder_format.idx), "role": "SUBTITLE_REPOSITIONED"})
                    safe_t = st + s_h + int(6 * EMU_PER_PT)
                    safe_h = max(int(sh * 0.32), int(sh * 0.90) - safe_t)
            else:
                sub_h = int(24 * EMU_PER_PT)
                sl, st, s_w, s_h = _clamp_box_to_canvas(safe_l, safe_t, safe_w, sub_h, sw, sh)
                sbox = slide.shapes.add_textbox(Emu(sl), Emu(st), Emu(s_w), Emu(s_h))
                sbox.name = "NonCoverSubtitleSlot"
                _populate_text_frame(sbox.text_frame, sub_nc_paras, 15.0, 14.5, min_lat, min_ea, accent_text_hex, accent_text_scheme, slide_part=slide.part)
                safe_t = st + s_h + int(6 * EMU_PER_PT)
                safe_h = max(int(sh * 0.32), int(sh * 0.90) - safe_t)

        if is_cover:
            sub_txt = s_spec.get("subtitle", "").strip()
            combined_sub_paras = []
            if sub_txt:
                if s_spec.get("subtitle_runs") and " ".join(p["text"] for p in s_spec["subtitle_runs"]) == sub_txt:
                    combined_sub_paras.extend(s_spec["subtitle_runs"])
                else:
                    combined_sub_paras.append({"text": sub_txt, "level": 0})
            for cb in s_spec.get("bullets", []):
                if cb.get("text") and cb["text"] != sub_txt:
                    combined_sub_paras.append(cb)
            if combined_sub_paras:
                if sub_phs:
                    sph = sub_phs[0]
                    inh_sl, inh_st, inh_sw, inh_sh = resolve_placeholder_bbox(sph, layout_obj, layout_obj.slide_master, sw, sh)
                    if not _is_box_in_canvas(inh_sl, inh_st, inh_sw, inh_sh, sw, sh):
                        sl, st, s_w, s_h = _clamp_box_to_canvas(max(int(sw * 0.10), safe_l), int(sh * 0.56), min(int(sw * 0.80), safe_w), int(sh * 0.24), sw, sh)
                        sph.left, sph.top, sph.width, sph.height = Emu(sl), Emu(st), Emu(s_w), Emu(s_h)
                    elif inh_sl < safe_l - int(4 * EMU_PER_PT) or (inh_sl + inh_sw) > (safe_l + safe_w + int(4 * EMU_PER_PT)):
                        sl = max(inh_sl, safe_l)
                        s_w = max(int(sw * 0.40), min(inh_sw, safe_l + safe_w - sl))
                        sph.left, sph.top, sph.width, sph.height = Emu(sl), Emu(inh_st), Emu(s_w), Emu(inh_sh)
                    _populate_text_frame(
                        sph.text_frame, combined_sub_paras, 16.5, 15.0, min_lat, min_ea, accent_text_hex, accent_text_scheme,
                        align=PP_ALIGN.CENTER if title_phs and int(title_phs[0].placeholder_format.type) == 3 else PP_ALIGN.LEFT,
                        slide_part=slide.part,
                    )
                    populated_ph_ids.add(sph.shape_id)
                    bound_ph_indices.append({"idx": int(sph.placeholder_format.idx), "role": "SUBTITLE"})
                else:
                    sbox = slide.shapes.add_textbox(Emu(int(sw * 0.10)), Emu(int(sh * 0.58)), Emu(int(sw * 0.80)), Emu(int(sh * 0.24)))
                    _populate_text_frame(
                        sbox.text_frame, combined_sub_paras, 16.5, 15.0, min_lat, min_ea, accent_text_hex, accent_text_scheme,
                        align=PP_ALIGN.CENTER, slide_part=slide.part,
                    )
        else:
            bullets = s_spec.get("bullets", [])
            figs = s_spec.get("figures", [])
            tables = s_spec.get("tables", [])
            charts = s_spec.get("charts", [])
            d_groups = s_spec.get("diagram_groups", [])
            smartarts = s_spec.get("smartart_or_ole", [])
            gutter = int(sw * 0.025)
            has_visual_panel = bool(figs or charts or d_groups or smartarts)

            def _place_single_visual_item(vk: str, vobj: dict[str, Any], il: int, it: int, iw: int, ih: int) -> None:
                nonlocal embedded_groups_count, embedded_smartart_count
                cl, ct, cw, ch = _clamp_box_to_canvas(il, it, iw, ih, sw, sh)
                if vk == "fig":
                    embedded_figs_meta.append(
                        _place_aspect_locked_figure(
                            slide, prs, vobj, cl, ct, cw, ch, sw, sh, min_lat, min_ea, tx_hex, tx_scheme,
                            src_slide_lookup=src_slide_lookup, opc_state=opc_state,
                        )
                    )
                    return

                src_s_no = vobj.get("source_slide")
                src_sh_id = vobj.get("shape_id")
                if vobj.get("transplant_via_opc") and src_s_no in src_slide_lookup and src_sh_id is not None:
                    src_sld = src_slide_lookup[src_s_no]
                    src_shp = next((s_o for s_o in src_sld.shapes if int(getattr(s_o, "shape_id", -1)) == int(src_sh_id)), None)
                    if src_shp is not None:
                        if vk=="group" and vobj.get("member_shape_ids"):
                            src_shp=_editable_diagram(src_sld,vobj)
                        target_b = (cl, ct, cw, ch)
                        if vk == "group" and vobj.get("aspect_ratio"):
                            g_ar = float(vobj["aspect_ratio"])
                            sc_g = min(cw / max(1.0, g_ar * 1000.0), ch / 1000.0)
                            gw_fit = max(int(36 * EMU_PER_PT), int(round(g_ar * 1000.0 * sc_g)))
                            gh_fit = max(int(24 * EMU_PER_PT), int(round(1000.0 * sc_g)))
                            target_b = (cl + (cw - gw_fit) // 2, ct + (ch - gh_fit) // 2, gw_fit, gh_fit)
                        _transplant_source_shape(
                            src_sld, src_shp, slide, prs, target_b,
                            opc_state["memo"], opc_state["uris"], opc_state["counter"],
                        )
                        if vk == "chart":
                            embedded_charts_meta.append({"object_id": vobj.get("object_id"), "title": vobj.get("title", ""), "transplanted_via_opc": True, "box_emu": list(target_b)})
                        elif vk == "group":
                            embedded_groups_count += 1
                        else:
                            embedded_smartart_count += 1
                        return

                # Fallback for authored charts / authored diagram nodes without a starting_deck source shape
                if vk == "chart":
                    embedded_charts_meta.append(_place_authored_chart(slide, vobj, cl, ct, cw, ch, sw, sh, min_lat, accent_hex, tx_hex))
                elif vk == "group":
                    for node in vobj.get("nodes", []):
                        rx, ry, rw, rh = node.get("rel_box", [0.0, 0.0, 1.0, 1.0])
                        nl, nt, nw, nh = _clamp_box_to_canvas(cl + int(rx * cw), ct + int(ry * ch), max(int(30 * EMU_PER_PT), int(rw * cw)), max(int(20 * EMU_PER_PT), int(rh * ch)), sw, sh)
                        shp_n = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Emu(nl), Emu(nt), Emu(nw), Emu(nh))
                        shp_n.fill.solid()
                        shp_n.fill.fore_color.rgb = RGBColor(*(30, 41, 59) if is_dark else (239, 246, 255))
                        shp_n.line.color.rgb = RGBColor(*hex_to_rgb(accent_hex))
                        if node.get("text"):
                            _populate_text_frame(shp_n.text_frame, [{"text": str(node["text"]), "level": 0}], 12.5, 12.0, min_lat, min_ea, tx_hex, "", align=PP_ALIGN.CENTER, bold_l1=True)
                    embedded_groups_count += 1

            def _render_visual_stack(v_left: int, v_top: int, v_width: int, v_height: int) -> None:
                v_items: list[tuple[str, Any]] = (
                    [("fig", f) for f in figs]
                    + [("chart", c) for c in charts]
                    + [("group", g) for g in d_groups]
                    + [("smartart", sa) for sa in smartarts]
                )
                if not v_items:
                    return
                n_v = len(v_items)
                if n_v >= 2 and v_width >= int(sw * 0.58):
                    n_cols_v = 2 if n_v <= 4 else 3
                    n_rows_v = (n_v + n_cols_v - 1) // n_cols_v
                    cw_v = max(int(48 * EMU_PER_PT), (v_width - gutter * (n_cols_v - 1)) // n_cols_v)
                    rh_v = max(int(40 * EMU_PER_PT), (v_height - int(6 * EMU_PER_PT) * (n_rows_v - 1)) // max(1, n_rows_v))
                    for vi, (vk, vobj) in enumerate(v_items):
                        r_v, c_v = vi // n_cols_v, vi % n_cols_v
                        _place_single_visual_item(vk, vobj, v_left + c_v * (cw_v + gutter), v_top + r_v * (rh_v + int(6 * EMU_PER_PT)), cw_v, rh_v)
                else:
                    slot_h = max(int(36 * EMU_PER_PT), (v_height - int(6 * EMU_PER_PT) * (n_v - 1)) // max(1, n_v))
                    for vi, (vk, vobj) in enumerate(v_items):
                        _place_single_visual_item(vk, vobj, v_left, v_top + vi * (slot_h + int(6 * EMU_PER_PT)), v_width, slot_h)

            def _fill_body_slot(target_bph, bl: int, bt: int, bw: int, bh: int, b_items: list[dict[str, Any]], role_tag: str, apply_geom: bool = True) -> float:
                l1_pt, l2_pt, req_pt, b_fits = _choose_body_font_size(b_items, bw, bh)
                if not b_fits:
                    # Try expanding into any available vertical slack above footer guard!
                    max_avail_h = max(bh, int(sh * 0.89) - bt)
                    if max_avail_h > bh + int(12 * EMU_PER_PT):
                        bh = max_avail_h
                        apply_geom = True
                        l1_pt, l2_pt, req_pt, b_fits = _choose_body_font_size(b_items, bw, bh)
                if not b_fits:
                    fit_failures.append({"slide": idx, "object": role_tag, "required_pt": req_pt, "available_pt": round(bh / EMU_PER_PT, 1)})
                if target_bph is not None:
                    if apply_geom:
                        target_bph.left, target_bph.top, target_bph.width, target_bph.height = Emu(bl), Emu(bt), Emu(bw), Emu(bh)
                    _populate_text_frame(target_bph.text_frame, b_items, l1_pt, l2_pt, min_lat, min_ea, tx_hex, tx_scheme, slide_part=slide.part)
                    populated_ph_ids.add(target_bph.shape_id)
                    bound_ph_indices.append({"idx": int(target_bph.placeholder_format.idx), "role": role_tag})
                else:
                    tb = slide.shapes.add_textbox(Emu(bl), Emu(bt), Emu(bw), Emu(bh))
                    _populate_text_frame(tb.text_frame, b_items, l1_pt, l2_pt, min_lat, min_ea, tx_hex, tx_scheme, add_bullet_glyph_if_uninherited=True, slide_part=slide.part)
                return l1_pt

            if has_visual_panel and tables:
                left_w = int((safe_w - gutter) * 0.52)
                right_w = safe_w - gutter - left_w
                right_l = safe_l + left_w + gutter
                cur_top = safe_t
                rem_left_h = safe_h
                if bullets:
                    bh = min(int(safe_h * 0.36), max(int(56 * EMU_PER_PT), int(len(bullets) * 24 * EMU_PER_PT)))
                    bl, bt, bw, bh = _clamp_box_to_canvas(safe_l, cur_top, left_w, bh, sw, sh)
                    body_font_recorded = _fill_body_slot(body_phs[0] if body_phs else None, bl, bt, bw, bh, bullets, "BODY_PARTITIONED", True)
                    cur_top = bt + bh + int(6 * EMU_PER_PT)
                    rem_left_h = max(int(64 * EMU_PER_PT), safe_t + safe_h - cur_top)
                per_tbl_h = rem_left_h // max(1, len(tables))
                for t_i, tbl_item in enumerate(tables):
                    tf_res = _place_styled_table(slide, tbl_item, safe_l, cur_top + t_i * per_tbl_h, left_w, per_tbl_h - int(3 * EMU_PER_PT), sw, sh, min_lat, min_ea, accent_hex, tx_hex, is_dark,source_slides=src_slide_lookup)
                    if "source_cell_styles" in tf_res:
                        table_style_records.append(tf_res["source_cell_styles"])
                        for item in tf_res["source_cell_styles"]["manual_review"]:
                            deviations.append({"slide":idx,"kind":"table_text_review","object_id":tbl_item.get("object_id"),
                                               "detail":str(item)})
                    if not tf_res["fits"]:
                        fit_failures.append({"slide": idx, "object": f"table_{t_i+1}", "required_pt": tf_res["required_pt"], "available_pt": tf_res["available_pt"]})
                _render_visual_stack(right_l, safe_t, right_w, safe_h)

            elif ((len(figs) + len(charts) + len(d_groups) + len(smartarts)) >= 2
                  or (len(d_groups)==1 and d_groups[0].get("member_shape_ids")
                      and d_groups[0].get("aspect_ratio",0)>=1.45 and len(bullets)<=3)):
                cur_top = safe_t
                rem_h = safe_h
                if bullets:
                    bh = min(int(safe_h * 0.36), max(int(56 * EMU_PER_PT), int(len(bullets) * 24 * EMU_PER_PT)))
                    bl, bt, bw, bh = _clamp_box_to_canvas(safe_l, cur_top, safe_w, bh, sw, sh)
                    body_font_recorded = _fill_body_slot(body_phs[0] if body_phs else None, bl, bt, bw, bh, bullets, "BODY_TOP_BAND", True)
                    cur_top = bt + bh + int(8 * EMU_PER_PT)
                    rem_h = max(int(96 * EMU_PER_PT), safe_t + safe_h - cur_top)
                _render_visual_stack(safe_l, cur_top, safe_w, rem_h)

            elif has_visual_panel and bullets:
                # Check true horizontal rectangle separation between body_phs[0] and body_phs[1]!
                used_native_2col = False
                if len(body_phs) >= 2:
                    l0, t0, w0, h0 = resolve_placeholder_bbox(body_phs[0], layout_obj, layout_obj.slide_master, sw, sh)
                    l1, t1, w1, h1 = resolve_placeholder_bbox(body_phs[1], layout_obj, layout_obj.slide_master, sw, sh)
                    if (
                        l1 >= (l0 + w0 - int(4 * EMU_PER_PT))
                        and _is_box_in_canvas(l0, t0, w0, h0, sw, sh)
                        and _is_box_in_canvas(l1, t1, w1, h1, sw, sh)
                        and l0 >= safe_l - int(4 * EMU_PER_PT)
                        and (l1 + w1) <= safe_l + safe_w + int(4 * EMU_PER_PT)
                    ):
                        used_native_2col = True
                        apply_left = False
                        if t0 < safe_t:
                            t0 = safe_t
                            h0 = max(int(80 * EMU_PER_PT), min(t0 + h0, safe_t + safe_h) - t0)
                            apply_left = True
                        body_font_recorded = _fill_body_slot(body_phs[0], l0, t0, w0, h0, bullets, "BODY_LEFT_COL_INHERITED", apply_left)
                        vt = max(safe_t, t1)
                        vh = max(int(80 * EMU_PER_PT), min(t1 + h1, safe_t + safe_h) - vt)
                        _render_visual_stack(l1, vt, w1, vh)
                if not used_native_2col:
                    left_w = int((safe_w - gutter) * 0.48)
                    right_w = safe_w - gutter - left_w
                    right_l = safe_l + left_w + gutter
                    bl, bt, bw, bh = _clamp_box_to_canvas(safe_l, safe_t, left_w, safe_h, sw, sh)
                    if body_phs:
                        deviations.append({
                            "slide": idx,
                            "type": "partitioned_single_body_placeholder_for_media",
                            "detail": f"Resized BODY placeholder idx={int(body_phs[0].placeholder_format.idx)} to left column for side-by-side visual.",
                        })
                    body_font_recorded = _fill_body_slot(body_phs[0] if body_phs else None, bl, bt, bw, bh, bullets, "BODY_LEFT_COL", True)
                    _render_visual_stack(right_l, safe_t, right_w, safe_h)

            elif has_visual_panel and not bullets:
                _render_visual_stack(safe_l, safe_t, safe_w, safe_h)

            elif tables:
                cur_top = safe_t
                rem_h = safe_h
                if bullets:
                    bh = min(int(safe_h * 0.36), max(int(54 * EMU_PER_PT), int(len(bullets) * 23 * EMU_PER_PT)))
                    bl, bt, bw, bh = _clamp_box_to_canvas(safe_l, cur_top, safe_w, bh, sw, sh)
                    body_font_recorded = _fill_body_slot(body_phs[0] if body_phs else None, bl, bt, bw, bh, bullets, "BODY_ABOVE_TABLE", True)
                    cur_top = bt + bh + int(8 * EMU_PER_PT)
                    rem_h = max(int(80 * EMU_PER_PT), safe_t + safe_h - cur_top)
                per_t_h = rem_h // max(1, len(tables))
                for t_idx, tbl_item in enumerate(tables):
                    tf_res = _place_styled_table(slide, tbl_item, safe_l, cur_top + t_idx * per_t_h, safe_w, per_t_h - int(3 * EMU_PER_PT), sw, sh, min_lat, min_ea, accent_hex, tx_hex, is_dark,source_slides=src_slide_lookup)
                    if "source_cell_styles" in tf_res:
                        table_style_records.append(tf_res["source_cell_styles"])
                        for item in tf_res["source_cell_styles"]["manual_review"]:
                            deviations.append({"slide":idx,"kind":"table_text_review","object_id":tbl_item.get("object_id"),
                                               "detail":str(item)})
                    if not tf_res["fits"]:
                        fit_failures.append({"slide": idx, "object": f"table_{t_idx+1}", "required_pt": tf_res["required_pt"], "available_pt": tf_res["available_pt"]})

            elif desired_role == "two_column" and len(bullets) >= 4:
                mid = (len(bullets) + 1) // 2
                cols = [bullets[:mid], bullets[mid:]]
                col_w = (safe_w - gutter) // 2
                for c_idx, c_bullets in enumerate(cols):
                    if c_idx < len(body_phs) and len(body_phs) >= 2:
                        bph = body_phs[c_idx]
                        inh_l, inh_t, inh_w, inh_h = resolve_placeholder_bbox(bph, layout_obj, layout_obj.slide_master, sw, sh)
                        in_safe = (
                            _is_box_in_canvas(inh_l, inh_t, inh_w, inh_h, sw, sh)
                            and inh_l >= safe_l - int(4 * EMU_PER_PT)
                            and (inh_l + inh_w) <= safe_l + safe_w + int(4 * EMU_PER_PT)
                            and inh_t >= safe_t - int(8 * EMU_PER_PT)
                            and (inh_t + inh_h) <= int(sh * 0.90)
                        )
                        if in_safe:
                            f_pt = _fill_body_slot(bph, inh_l, inh_t, inh_w, inh_h, c_bullets, f"BODY_COL_{c_idx+1}_INHERITED", False)
                        else:
                            cl, ct, cw, ch = _clamp_box_to_canvas(safe_l + c_idx * (col_w + gutter), safe_t, col_w, safe_h, sw, sh)
                            f_pt = _fill_body_slot(bph, cl, ct, cw, ch, c_bullets, f"BODY_COL_{c_idx+1}", True)
                    else:
                        cl, ct, cw, ch = _clamp_box_to_canvas(safe_l + c_idx * (col_w + gutter), safe_t, col_w, safe_h, sw, sh)
                        f_pt = _fill_body_slot(body_phs[c_idx] if c_idx < len(body_phs) else None, cl, ct, cw, ch, c_bullets, f"BODY_COL_{c_idx+1}", True)
                        if c_idx >= len(body_phs):
                            deviations.append({
                                "slide": idx,
                                "type": "synthesized_second_column_slot",
                                "detail": f"Layout '{layout_meta['name']}' had <2 BODY placeholders; synthesized aligned right-column slot.",
                            })
                    body_font_recorded = f_pt if body_font_recorded is None else min(body_font_recorded, f_pt)

            else:
                if body_phs:
                    bph = body_phs[0]
                    inh_bl, inh_bt, inh_bw, inh_bh = resolve_placeholder_bbox(bph, layout_obj, layout_obj.slide_master, sw, sh)
                    in_safe = (
                        _is_box_in_canvas(inh_bl, inh_bt, inh_bw, inh_bh, sw, sh)
                        and inh_bl >= safe_l - int(4 * EMU_PER_PT)
                        and (inh_bl + inh_bw) <= safe_l + safe_w + int(4 * EMU_PER_PT)
                        and inh_bt >= safe_t - int(8 * EMU_PER_PT)
                        and (inh_bt + inh_bh) <= int(sh * 0.90)
                    )
                    if in_safe:
                        body_font_recorded = _fill_body_slot(bph, inh_bl, inh_bt, inh_bw, inh_bh, bullets, "BODY_INHERITED", False)
                    else:
                        bl, bt, bw, bh = _clamp_box_to_canvas(safe_l, safe_t, safe_w, safe_h, sw, sh)
                        body_font_recorded = _fill_body_slot(bph, bl, bt, bw, bh, bullets, "BODY_OBSTACLE_ADJUSTED", True)
                elif bullets:
                    bl, bt, bw, bh = _clamp_box_to_canvas(safe_l, safe_t, safe_w, safe_h, sw, sh)
                    body_font_recorded = _fill_body_slot(None, bl, bt, bw, bh, bullets, "BODY_SYNTHESIZED", True)
                    deviations.append({
                        "slide": idx,
                        "type": "missing_body_placeholder_fallback",
                        "detail": f"Layout '{layout_meta['name']}' lacked BODY placeholder; synthesized safe-margin textbox.",
                    })

            # 3. Attach unified Footer & Slide Number on non-cover slides 2..N
            f_modes = _attach_footer_and_slide_number(
                slide=slide,
                layout=layout_obj,
                layout_meta=layout_meta,
                slide_idx=idx,
                footer_text=s_spec.get("footer_text") or slide_plan.get("unified_footer_text", ""),
                slide_w=sw,
                slide_h=sh,
                footer_top_guard=safe_t + safe_h,
                latin_font=min_lat,
                ea_font=min_ea,
                text_hex=tx_hex,
                scheme_key=tx_scheme,
                deviations=deviations,
            )
            populated_ph_ids.update(f_modes.get("_populated_shape_ids", set()))

        # 4. Remove unpopulated placeholders cleanly
        for ph in list(slide.placeholders):
            if ph.shape_id not in populated_ph_ids:
                parent = ph._element.getparent()
                if parent is not None:
                    parent.remove(ph._element)

        # 5. Populate Speaker Notes
        notes_text = s_spec.get("speaker_notes", "").strip()
        if notes_text:
            ntf = slide.notes_slide.notes_text_frame
            if ntf is not None:
                ntf.text = notes_text

        slide_records.append({
            "table_text_fidelity":table_style_records,
            "slide_number": idx,
            "source_slide_number": s_spec.get("source_slide_number"),
            "source_slide_numbers": s_spec.get("source_slide_numbers", [s_spec["source_slide_number"]] if s_spec.get("source_slide_number") else []),
            "migration_status": s_spec.get("migration_status", "authored"),
            "section_role": s_spec.get("section_role", "results"),
            "requested_layout_role": desired_role,
            "applied_layout_name": layout_obj.name,
            "applied_layout_partname": layout_meta["layout_partname"],
            "applied_layout_idx": layout_meta["layout_idx"],
            "master_idx": layout_meta["master_idx"],
            "master_partname": layout_meta["master_partname"],
            "effective_theme": {
                "bg_hex": bg_hex,
                "primary_text_hex": tx_hex,
                "accent_hex": accent_hex,
                "is_dark_slide": is_dark,
                "wcag_contrast_ratio": wcag_contrast_ratio(tx_hex, bg_hex),
                "major_latin": maj_lat,
                "minor_latin": min_lat,
                "major_ea": maj_ea,
                "minor_ea": min_ea,
            },
            "bound_placeholders": bound_ph_indices,
            "title": title_text,
            "title_mode": title_mode,
            "title_font_pt": t_pt,
            "body_font_pt": body_font_recorded,
            "inherited_placeholder_count": len(list(slide.placeholders)),
            "embedded_figures": embedded_figs_meta,
            "embedded_charts": embedded_charts_meta,
            "embedded_groups_count": embedded_groups_count,
            "embedded_smartart_count": embedded_smartart_count,
            "table_count": len(s_spec.get("tables", [])),
            "unsupported_objects": s_spec.get("unsupported_objects", []),
            "evidence": s_spec.get("evidence", {}),
        })

    output_pptx_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(output_pptx_path))

    # Aggregate per-master fonts and substitutions accurately across all used masters
    used_master_indices = sorted({sr["master_idx"] for sr in slide_records} or {0})
    masters_font_report = [
        {
            "master_idx": mi,
            "master_partname": template_profile["masters"][mi]["master_partname"],
            "resolved_fonts": template_profile["masters"][mi]["resolved_fonts"],
            "effective_bg_hex": template_profile["masters"][mi]["effective_bg_hex"],
            "wcag_contrast_ratio": template_profile["masters"][mi]["primary_contrast_ratio"],
        }
        for mi in used_master_indices
    ]
    all_subs = [
        dict(sub, master_idx=mi)
        for mi in used_master_indices
        for sub in template_profile["masters"][mi]["resolved_fonts"].get("substitutions", [])
    ]

    return {
        "output_pptx": str(output_pptx_path.resolve()),
        "template_used": str(tpl_path.resolve()),
        "template_sha256_16": template_profile.get("template_sha256_16", ""),
        "removed_template_sample_slides": removed_samples,
        "removed_inherited_demo_shapes": removed_demo_shapes,
        "slide_count": len(slides_spec),
        "canvas_aspect_ratio": template_profile["aspect_ratio"],
        "slide_width_emu": sw,
        "slide_height_emu": sh,
        "masters_used": masters_font_report,
        "resolved_fonts": {
            "major_latin": masters_font_report[0]["resolved_fonts"]["major_latin"],
            "minor_latin": masters_font_report[0]["resolved_fonts"]["minor_latin"],
            "major_ea": masters_font_report[0]["resolved_fonts"]["major_ea"],
            "minor_ea": masters_font_report[0]["resolved_fonts"]["minor_ea"],
            "substitutions": all_subs,
        },
        "theme_contrast": {
            "effective_bg_hex": masters_font_report[0]["effective_bg_hex"],
            "wcag_contrast_ratio": masters_font_report[0]["wcag_contrast_ratio"],
        },
        "fit_failures": fit_failures,
        "slides": slide_records,
        "deviations_and_fallbacks": deviations,
    }
