#!/usr/bin/env python3
"""Master/Layout-Inheriting Academic Deck Builder, Plan Validator & OPC Migrator (v3.0).

Key v3.0 guarantees (100% Python 3.10+ compatible — zero backslashes inside f-strings):
1. Unified Strict Plan Loader (`load_and_validate_deck_spec`) shared across all CLI entry points:
   - Rejects non-dict slides, `bool`/`float` integer fields, negative/non-finite durations,
     mismatched slide ordinals, duplicate `source_slide_number` retentions, and nonexistent
     `target_shape_id` / `target_placeholder_idx` (including grouped child shapes) with exact
     JSON Pointer diagnostics (`blocking`, `warnings`, `actions`).
   - Enforces `frozen` constraints (`exact_slide_count` or `[min_slides, max_slides]`) without
     turning advisory `suggested_slide_count` defaults into hard failures.
   - Allocates deterministic integer `allocated_seconds` summing to exact `round(duration * 60)`.
2. Explicit Preservation Contract (`requested_operation`, `executed_operation`, `preservation_mode`):
   - Consumed identically by `render_and_audit.py` (fixing the v2 `operation` vs `action` mismatch).
   - Same-package `keep` leaves slide XML and `notes_slide` untouched; `edit_in_place` requires
     explicit `clear_bullets: true` to clear text and explicit `replace_target_shape_id` to replace
     an existing visual.
3. Aspect-Preserving Multi-Master Cross-Package OPC Migration:
   - Preallocates destination slides so internal slide-to-slide hyperlinks remap to retained
     destination slides (and dead links to removed slides are stripped instead of recursively
     cloning unretained slides/masters).
   - Checks destination part-name occupancy, rewrites all `r:*` relationship attributes, assigns
     unique destination `<p:cNvPr>` shape IDs, and emits `source_shape_to_dest_map` so cross-package
     `edit_in_place` targets exact migrated shapes (including grouped children).
   - Preserves aspect ratio (`min(sx, sy)`) on migrated images and `<p:grpSp>` groups, scales table
     `<a:gridCol>` / `<a:tr>` dimensions directly, preserves multi-body placeholders and run styles,
     and extracts theme fonts/colors from each slide's own `slide_master`.
4. Post-Save Semantic Package Integrity Verification (`verify_saved_pptx_integrity`) & Positive Fit:
   - Preserves leading minus signs on negative metrics (`-12 ms`), weights native table column widths
     by content length with per-cell fit checks, and reserves key empirical results even on 4-slide
     short-talk budgets.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import io
import json
import math
import posixpath
import re
import zipfile
from pathlib import Path
from typing import Any

from lxml import etree  # type: ignore
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE_TYPE, PP_PLACEHOLDER
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.opc.package import Part
from pptx.opc.packuri import PackURI
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt

EMU_PER_PT = 12700
EMU_PER_INCH = 914400
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PML_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
DML_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"

TITLE_PH_TYPES = {PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE}
SUBTITLE_PH_TYPES = {PP_PLACEHOLDER.SUBTITLE}
CONTENT_PH_TYPES = {PP_PLACEHOLDER.BODY, PP_PLACEHOLDER.OBJECT}
PICTURE_PH_TYPES = {PP_PLACEHOLDER.PICTURE}
TABLE_PH_TYPES = {PP_PLACEHOLDER.TABLE}
META_PH_TYPES = {PP_PLACEHOLDER.FOOTER, PP_PLACEHOLDER.SLIDE_NUMBER, PP_PLACEHOLDER.DATE}

ALLOWED_OPERATIONS = {"add", "keep", "edit_in_place", "replace", "split"}
ALLOWED_NARRATIVE_ROLES = {
    "cover",
    "problem_motivation",
    "prior_work_gap",
    "method_overview",
    "core_mechanism",
    "experimental_setup",
    "key_results",
    "ablation_analysis",
    "case_or_error_analysis",
    "limitations_discussion",
    "conclusion_takeaways",
}

GENERIC_TITLES = {
    "introduction", "background", "method", "methods", "methodology", "experiment", "experiments",
    "results", "discussion", "conclusion", "conclusions", "limitation", "limitations", "summary",
    "related work", "ablation", "overview", "引言", "研究背景", "背景", "方法", "研究方法",
    "实验", "实验结果", "结果", "讨论", "结论", "总结", "局限性", "相关工作", "消融实验", "概述",
}

SAMPLE_TEXT_MARKERS = (
    "click to add", "lorem ipsum", "title layout", "subtitle placeholder",
    "单击此处", "点击添加", "在此输入", "标题文本", "副标题文本", "母版标题样式",
)


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_finite_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def compute_text_jaccard(text_a: str, text_b: str) -> float:
    """Character 2-gram + word token Jaccard similarity for CJK & English redundancy checking."""
    def tokenize(s: str) -> set[str]:
        s_clean = re.sub(r"[^\w\u4e00-\u9fff]+", " ", s.lower()).strip()
        if not s_clean:
            return set()
        tokens: set[str] = set()
        for w in s_clean.split():
            if re.search(r"[\u4e00-\u9fff]", w):
                if len(w) == 1:
                    tokens.add(w)
                else:
                    for i in range(len(w) - 1):
                        tokens.add(w[i : i + 2])
            elif len(w) > 2:
                tokens.add(w)
        return tokens

    ta, tb = tokenize(text_a), tokenize(text_b)
    if not ta or not tb:
        return 0.0
    return round(len(ta & tb) / max(1, len(ta | tb)), 4)


def estimate_text_units(text: str) -> float:
    """Estimate horizontal width in `em` units (CJK ~ 1.05 em, uppercase ~ 0.66 em, ASCII ~ 0.56 em)."""
    units = 0.0
    for ch in text:
        o = ord(ch)
        if (0x4E00 <= o <= 0x9FFF) or (0x3000 <= o <= 0x303F) or (0xFF00 <= o <= 0xFFEF):
            units += 1.05
        elif ch.isupper():
            units += 0.66
        else:
            units += 0.56
    return max(0.5, units)


def count_cjk_and_words(text: str) -> dict[str, int]:
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    en_words = len(re.findall(r"[A-Za-z0-9]+(?:[-'.][A-Za-z0-9]+)*", text))
    return {"cjk_chars": cjk, "en_words": en_words}


def estimate_required_height_emu(
    paragraphs: list[tuple[str, int]],
    box_width_emu: int,
    base_font_pt: float,
    line_spacing: float = 1.22,
    space_after_pt: float = 5.0,
    horiz_margin_emu: int = 182880,
    vert_margin_emu: int = 137160,
    bullet_indent_allowance_pt: float = 14.0,
) -> int:
    usable_w_pt = max(32.0, (box_width_emu - horiz_margin_emu) / EMU_PER_PT)
    total_pt = 0.0
    for txt, level in paragraphs:
        f_pt = max(9.0, base_font_pt - (1.5 if level > 0 else 0.0))
        indent_pt = 18.0 * level + bullet_indent_allowance_pt
        line_cap_em = max(2.5, (usable_w_pt - indent_pt) / f_pt)
        em_len = estimate_text_units(txt)
        n_lines = max(1, int(math.ceil(em_len / line_cap_em)))
        total_pt += n_lines * f_pt * line_spacing + space_after_pt
    return int(total_pt * EMU_PER_PT) + vert_margin_emu


def choose_fitted_font_pt(
    paragraphs: list[tuple[str, int]],
    box_width_emu: int,
    box_height_emu: int,
    preferred_pt: float,
    floor_pt: float,
    line_spacing: float = 1.22,
    space_after_pt: float = 5.0,
) -> tuple[float, int, bool]:
    """Return `(chosen_font_pt, required_height_emu, fits_without_overflow)`."""
    pt = float(preferred_pt)
    safe_h = int(box_height_emu * 0.95)
    while pt >= floor_pt:
        req = estimate_required_height_emu(
            paragraphs, box_width_emu, pt, line_spacing=line_spacing, space_after_pt=space_after_pt
        )
        if req <= safe_h:
            return round(pt, 1), req, True
        pt -= 0.5
    req_floor = estimate_required_height_emu(
        paragraphs, box_width_emu, floor_pt, line_spacing=line_spacing, space_after_pt=space_after_pt
    )
    return round(floor_pt, 1), req_floor, (req_floor <= int(box_height_emu * 1.04))


def extract_theme_profile_for_master(master: Any) -> dict[str, Any]:
    """Extract major/minor fonts and theme RGB colors from a specific `SlideMaster`."""
    profile: dict[str, Any] = {
        "major_latin": None,
        "major_ea": None,
        "minor_latin": None,
        "minor_ea": None,
        "colors": {},
    }
    if master is None:
        return profile
    try:
        theme_blob = None
        for rel in master.part.rels.values():
            if "theme" in rel.reltype and not rel.is_external:
                theme_blob = rel.target_part.blob
                break
        if not theme_blob:
            return profile
        root = etree.fromstring(theme_blob)
        ns = {"a": DML_NS}
        clr = root.find(".//a:clrScheme", ns)
        if clr is not None:
            for tag in ("dk1", "lt1", "dk2", "lt2", "accent1", "accent2", "accent3", "accent4"):
                el = clr.find(f"a:{tag}", ns)
                if el is not None:
                    srgb = el.find("a:srgbClr", ns)
                    sys_clr = el.find("a:sysClr", ns)
                    if srgb is not None and srgb.get("val"):
                        profile["colors"][tag] = srgb.get("val")
                    elif sys_clr is not None and sys_clr.get("lastClr"):
                        profile["colors"][tag] = sys_clr.get("lastClr")
        fnt = root.find(".//a:fontScheme", ns)
        if fnt is not None:
            maj_lat = fnt.find("a:majorFont/a:latin", ns)
            maj_ea = fnt.find("a:majorFont/a:ea", ns)
            min_lat = fnt.find("a:minorFont/a:latin", ns)
            min_ea = fnt.find("a:minorFont/a:ea", ns)
            if maj_lat is not None and maj_lat.get("typeface"):
                profile["major_latin"] = maj_lat.get("typeface")
            if maj_ea is not None and maj_ea.get("typeface"):
                profile["major_ea"] = maj_ea.get("typeface")
            if min_lat is not None and min_lat.get("typeface"):
                profile["minor_latin"] = min_lat.get("typeface")
            if min_ea is not None and min_ea.get("typeface"):
                profile["minor_ea"] = min_ea.get("typeface")
    except Exception:
        pass
    return profile


def extract_theme_profile(prs: Presentation, master_index: int = 0) -> dict[str, Any]:
    if not prs.slide_masters:
        return {"major_latin": None, "major_ea": None, "minor_latin": None, "minor_ea": None, "colors": {}}
    idx = max(0, min(master_index, len(prs.slide_masters) - 1))
    return extract_theme_profile_for_master(prs.slide_masters[idx])


def resolve_shape_bbox(shp: Any, layout: Any, sw: int, sh: int) -> tuple[int, int, int, int]:
    """Resolve `(left, top, width, height)` in EMU across slide -> layout -> master placeholder inheritance."""
    x = int(shp.left or 0)
    y = int(shp.top or 0)
    w = int(shp.width or 0)
    h = int(shp.height or 0)
    if w > 0 and h > 0:
        return x, y, w, h

    if getattr(shp, "is_placeholder", False):
        pht = shp.placeholder_format.type
        idx = int(shp.placeholder_format.idx)
        if layout is not None:
            for lph in layout.placeholders:
                if int(lph.placeholder_format.idx) == idx and lph is not shp:
                    if w <= 0 and int(lph.width or 0) > 0:
                        x = int(lph.left or 0)
                        w = int(lph.width or 0)
                    if h <= 0 and int(lph.height or 0) > 0:
                        y = int(lph.top or 0)
                        h = int(lph.height or 0)
                    break
            master = getattr(layout, "slide_master", None)
            if (w <= 0 or h <= 0) and master is not None:
                equiv_types = {pht}
                if pht in (PP_PLACEHOLDER.OBJECT, PP_PLACEHOLDER.SUBTITLE, PP_PLACEHOLDER.PICTURE, PP_PLACEHOLDER.TABLE):
                    equiv_types.add(PP_PLACEHOLDER.BODY)
                if pht == PP_PLACEHOLDER.CENTER_TITLE:
                    equiv_types.add(PP_PLACEHOLDER.TITLE)
                for mph in master.placeholders:
                    if mph.placeholder_format.type in equiv_types:
                        if w <= 0 and int(mph.width or 0) > 0:
                            x = int(mph.left or 0)
                            w = int(mph.width or 0)
                        if h <= 0 and int(mph.height or 0) > 0:
                            y = int(mph.top or 0)
                            h = int(mph.height or 0)
                        break

        if w <= 0:
            x = int(sw * 0.06)
            w = int(sw * 0.88)
        if h <= 0:
            if pht in TITLE_PH_TYPES:
                y = int(sh * 0.04)
                h = int(sh * 0.14)
            elif pht in META_PH_TYPES:
                y = int(sh * 0.92)
                h = int(sh * 0.05)
            else:
                y = int(sh * 0.22)
                h = int(sh * 0.66)
    return x, y, w, h


def _categorize_layout(layout: Any, slide_w: int, slide_h: int) -> dict[str, Any]:
    phs_info: list[dict[str, Any]] = []
    title_phs: list[dict[str, Any]] = []
    subtitle_phs: list[dict[str, Any]] = []
    content_phs: list[dict[str, Any]] = []
    small_caption_phs: list[dict[str, Any]] = []
    pic_phs: list[dict[str, Any]] = []
    table_phs: list[dict[str, Any]] = []
    meta_phs: list[dict[str, Any]] = []

    for ph in layout.placeholders:
        pht = ph.placeholder_format.type
        px, py, pw, ph_h = resolve_shape_bbox(ph, layout, slide_w, slide_h)
        entry = {
            "idx": int(ph.placeholder_format.idx),
            "type": str(pht),
            "name": ph.name,
            "left": px,
            "top": py,
            "width": pw,
            "height": ph_h,
            "area": max(0, pw) * max(0, ph_h),
        }
        phs_info.append(entry)
        if pht in TITLE_PH_TYPES:
            title_phs.append(entry)
        elif pht in SUBTITLE_PH_TYPES:
            subtitle_phs.append(entry)
        elif pht in PICTURE_PH_TYPES:
            pic_phs.append(entry)
        elif pht in TABLE_PH_TYPES:
            table_phs.append(entry)
        elif pht in CONTENT_PH_TYPES:
            if "vertical" not in layout.name.lower() and "竖排" not in layout.name:
                # Separate genuine body columns from shallow sub-header/caption bars (e.g. `Comparison`, `Picture with Caption`)!
                if ph_h >= int(slide_h * 0.25) and pw >= int(slide_w * 0.20):
                    content_phs.append(entry)
                else:
                    small_caption_phs.append(entry)
        elif pht in META_PH_TYPES:
            meta_phs.append(entry)

    lname = layout.name.lower()
    is_vertical = ("vertical" in lname or "竖排" in layout.name or "垂直" in layout.name)

    if is_vertical:
        cat = "vertical_special"
    elif any(p["type"].startswith("CENTER_TITLE") for p in title_phs) or (title_phs and subtitle_phs and not content_phs):
        cat = "title_cover"
    elif "section" in lname or "节标题" in layout.name or "章节" in layout.name:
        cat = "section_header"
    elif title_phs and (title_phs[0]["top"] > int(slide_h * 0.28) or title_phs[0]["width"] < int(slide_w * 0.50)):
        # Photo-album bottom-title (`Picture with Caption`) or narrow sidebar-title (`Content with Caption`) layouts
        cat = "special_caption_layout"
    elif pic_phs and (content_phs or title_phs):
        cat = "picture_with_caption"
    elif len(content_phs) >= 2:
        cat = "two_column"
    elif len(content_phs) == 1 and title_phs:
        cat = "title_and_content"
    elif title_phs and not content_phs and not pic_phs and not table_phs:
        cat = "title_only"
    else:
        cat = "blank"

    total_content_area = sum(c["area"] for c in content_phs) + sum(p["area"] for p in pic_phs) + sum(t["area"] for t in table_phs)

    return {
        "name": layout.name,
        "semantic_category": cat,
        "placeholders": phs_info,
        "title_idxs": [p["idx"] for p in title_phs],
        "subtitle_idxs": [p["idx"] for p in subtitle_phs],
        "content_idxs": [p["idx"] for p in sorted(content_phs, key=lambda x: (x["left"], x["top"]))],
        "small_caption_idxs": [p["idx"] for p in sorted(small_caption_phs, key=lambda x: (x["left"], x["top"]))],
        "picture_idxs": [p["idx"] for p in sorted(pic_phs, key=lambda x: (x["left"], x["top"]))],
        "table_idxs": [p["idx"] for p in sorted(table_phs, key=lambda x: (x["left"], x["top"]))],
        "meta_idxs": [p["idx"] for p in meta_phs],
        "content_capacity_area": total_content_area,
        "title_width_emu": title_phs[0]["width"] if title_phs else int(slide_w * 0.88),
        "title_height_emu": title_phs[0]["height"] if title_phs else int(slide_h * 0.12),
    }


def _iter_all_layouts(prs: Presentation) -> list[tuple[int, int, Any]]:
    out: list[tuple[int, int, Any]] = []
    g_idx = 0
    for m_idx, master in enumerate(prs.slide_masters):
        for lay in master.slide_layouts:
            out.append((g_idx, m_idx, lay))
            g_idx += 1
    if not out:
        for idx, lay in enumerate(prs.slide_layouts):
            out.append((idx, 0, lay))
    return out


def _extract_table_info(tbl: Any) -> dict[str, Any]:
    rows_out: list[list[str]] = []
    merged_spans: list[dict[str, int]] = []
    col_widths = [int(getattr(col, "width", 0) or 0) for col in tbl.columns]
    row_heights = [int(getattr(r, "height", 0) or 0) for r in tbl.rows]
    for r_i, row in enumerate(tbl.rows):
        r_vals: list[str] = []
        for c_i, cell in enumerate(row.cells):
            if getattr(cell, "is_merge_origin", False):
                merged_spans.append({
                    "row": r_i,
                    "col": c_i,
                    "span_height": int(getattr(cell, "span_height", 1)),
                    "span_width": int(getattr(cell, "span_width", 1)),
                })
            if getattr(cell, "is_spanned", False):
                r_vals.append("")
            else:
                r_vals.append(re.sub(r"\s+", " ", cell.text.strip()))
        rows_out.append(r_vals)
    return {
        "rows": rows_out,
        "merged_spans": merged_spans,
        "col_widths_emu": col_widths,
        "row_heights_emu": row_heights,
    }


def _inspect_shapes_recursive(
    shapes: Any,
    title_shp: Any,
    s_idx: int,
    media_out_dir: Path | None,
    bullets_out: list[str],
    tables_out: list[dict[str, Any]],
    images_out: list[dict[str, Any]],
    charts_out: list[dict[str, Any]],
    groups_out: list[dict[str, Any]],
    shape_inventory: list[dict[str, Any]],
    parent_group_id: int | None = None,
) -> None:
    for shp in shapes:
        sid = int(getattr(shp, "shape_id", 0))
        is_ph = bool(getattr(shp, "is_placeholder", False))
        ph_idx = int(shp.placeholder_format.idx) if is_ph else None
        ph_type = str(shp.placeholder_format.type) if is_ph else None
        shape_inventory.append({
            "shape_id": sid,
            "parent_group_id": parent_group_id,
            "name": shp.name,
            "shape_type": str(shp.shape_type),
            "has_text_frame": bool(getattr(shp, "has_text_frame", False)),
            "has_table": bool(getattr(shp, "has_table", False)),
            "has_chart": bool(getattr(shp, "has_chart", False)),
            "has_image": bool(shp.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(shp, "image")),
            "is_placeholder": is_ph,
            "placeholder_idx": ph_idx,
            "placeholder_type": ph_type,
        })
        if title_shp is not None and shp == title_shp:
            continue
        if shp.shape_type == MSO_SHAPE_TYPE.GROUP and hasattr(shp, "shapes"):
            g_texts: list[str] = []
            _inspect_shapes_recursive(
                shp.shapes, None, s_idx, media_out_dir, g_texts,
                tables_out, images_out, charts_out, groups_out, shape_inventory,
                parent_group_id=sid,
            )
            groups_out.append({
                "shape_id": sid,
                "parent_group_id": parent_group_id,
                "name": shp.name,
                "child_count": len(shp.shapes),
                "texts": g_texts,
            })
            bullets_out.extend(g_texts)
            continue
        if getattr(shp, "has_chart", False):
            try:
                ch = shp.chart
                ser_list = []
                cats: list[str] = []
                for plot in ch.plots:
                    try:
                        cats = [str(c) for c in (plot.categories or [])]
                    except Exception:
                        cats = []
                    for ser in plot.series:
                        vals = [round(float(v), 6) if v is not None else None for v in list(ser.values)[:50]]
                        ser_list.append({"name": str(ser.name or ""), "values": vals})
                xlsx_rels = [
                    str(r.target_part.partname)
                    for r in ch.part.rels.values()
                    if not r.is_external and "embeddings" in str(r.target_part.partname)
                ]
                charts_out.append({
                    "shape_id": sid,
                    "name": shp.name,
                    "chart_type": str(ch.chart_type),
                    "has_title": bool(ch.has_title),
                    "chart_title": ch.chart_title.text_frame.text.strip() if (ch.has_title and ch.chart_title.has_text_frame) else "",
                    "categories": cats,
                    "series": ser_list,
                    "embedded_workbooks": xlsx_rels,
                })
            except Exception as exc:
                charts_out.append({"shape_id": sid, "name": shp.name, "error": str(exc)})
        if getattr(shp, "has_table", False):
            tinfo = _extract_table_info(shp.table)
            tinfo["shape_id"] = sid
            tables_out.append(tinfo)
        if shp.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(shp, "image"):
            try:
                blob = shp.image.blob
                ext = shp.image.ext or "png"
                sha = hashlib.sha256(blob).hexdigest()[:12]
                saved_path = ""
                if media_out_dir is not None:
                    mp = media_out_dir / f"slide{s_idx:02d}_img_{sha}.{ext}"
                    mp.write_bytes(blob)
                    saved_path = str(mp)
                images_out.append({
                    "shape_id": sid,
                    "parent_group_id": parent_group_id,
                    "sha256_12": sha,
                    "ext": ext,
                    "saved_path": saved_path,
                    "left": int(shp.left or 0),
                    "top": int(shp.top or 0),
                    "width": int(shp.width or 0),
                    "height": int(shp.height or 0),
                })
            except Exception:
                pass
        if getattr(shp, "has_text_frame", False) and not (is_ph and shp.placeholder_format.type in META_PH_TYPES):
            for p in shp.text_frame.paragraphs:
                pt = p.text.strip()
                if pt:
                    bullets_out.append(pt)


def _resolve_best_slide_title(slide: Any) -> tuple[Any | None, str]:
    t_shp = slide.shapes.title
    if t_shp is not None and getattr(t_shp, "has_text_frame", False) and t_shp.text_frame.text.strip():
        return t_shp, t_shp.text_frame.text.strip()
    for shp in slide.shapes:
        if getattr(shp, "is_placeholder", False) and shp.placeholder_format.type in TITLE_PH_TYPES and shp.has_text_frame:
            if shp.text_frame.text.strip():
                return shp, shp.text_frame.text.strip()
    top_boxes: list[tuple[int, Any, str]] = []
    for shp in slide.shapes:
        if getattr(shp, "has_text_frame", False):
            if getattr(shp, "is_placeholder", False) and shp.placeholder_format.type in META_PH_TYPES:
                continue
            txt = shp.text_frame.text.strip()
            if txt:
                top_boxes.append((int(getattr(shp, "top", 0) or 0), shp, txt.splitlines()[0].strip()))
    if top_boxes:
        top_boxes.sort(key=lambda x: x[0])
        if top_boxes[0][0] <= int(Inches(1.6)):
            return top_boxes[0][1], top_boxes[0][2]
    return t_shp, ""


def inspect_pptx_file(pptx_path: Path, media_out_dir: Path | None = None) -> dict[str, Any]:
    """Inspect a template `.pptx` or starting deck `.pptx` across all slide masters, groups, charts & tables."""
    prs = Presentation(str(pptx_path))
    sw, sh = int(prs.slide_width), int(prs.slide_height)
    ar = round(sw / max(1, sh), 3)
    ar_label = "16:9" if abs(ar - 16 / 9) < 0.06 else ("4:3" if abs(ar - 4 / 3) < 0.06 else f"{ar}:1")

    masters_themes = [extract_theme_profile_for_master(m) for m in prs.slide_masters]
    theme = masters_themes[0] if masters_themes else {"major_latin": None, "major_ea": None, "minor_latin": None, "minor_ea": None, "colors": {}}

    all_lays = _iter_all_layouts(prs)
    layouts_catalog: list[dict[str, Any]] = []
    layout_part_to_meta: dict[str, dict[str, Any]] = {}
    for idx, m_idx, layout in all_lays:
        cat_info = _categorize_layout(layout, sw, sh)
        cat_info["layout_index"] = idx
        cat_info["master_index"] = m_idx
        layouts_catalog.append(cat_info)
        layout_part_to_meta[str(layout.part.partname)] = cat_info

    existing_slides: list[dict[str, Any]] = []
    if media_out_dir is not None:
        media_out_dir.mkdir(parents=True, exist_ok=True)

    sld_ids = [int(el.get("id", 0)) for el in prs.slides._sldIdLst]
    for s_idx, slide in enumerate(prs.slides, 1):
        title_shp, title_txt = _resolve_best_slide_title(slide)
        bullets: list[str] = []
        tables_found: list[dict[str, Any]] = []
        images_found: list[dict[str, Any]] = []
        charts_found: list[dict[str, Any]] = []
        groups_found: list[dict[str, Any]] = []
        shape_inventory: list[dict[str, Any]] = []

        _inspect_shapes_recursive(
            slide.shapes, title_shp, s_idx, media_out_dir,
            bullets, tables_found, images_found, charts_found, groups_found, shape_inventory,
        )

        notes_txt = ""
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            notes_txt = slide.notes_slide.notes_text_frame.text.strip()

        defects: list[str] = []
        combined_txt = (title_txt + " " + " ".join(bullets)).lower()
        has_any_visual_or_data = bool(images_found or tables_found or charts_found or groups_found)
        is_sample = any(m in combined_txt for m in SAMPLE_TEXT_MARKERS) or (
            not title_txt and not bullets and not has_any_visual_or_data
        )
        if is_sample:
            defects.append("template_sample_or_empty_slide")
        else:
            if s_idx > 1 and (not title_txt or title_txt.lower().strip(" :：.") in GENERIC_TITLES):
                defects.append("generic_non_assertion_title")
            top_non_group_paras = [
                p.text.strip()
                for shp in slide.shapes
                if shp != title_shp and shp.shape_type != MSO_SHAPE_TYPE.GROUP and getattr(shp, "has_text_frame", False)
                and not (getattr(shp, "is_placeholder", False) and shp.placeholder_format.type in META_PH_TYPES)
                for p in shp.text_frame.paragraphs
                if p.text.strip()
            ]
            if len(top_non_group_paras) > 5 or any(len(b) > 115 for b in top_non_group_paras):
                defects.append("paragraph_dump_or_excessive_density")
            if s_idx > 1 and not notes_txt:
                defects.append("missing_speaker_notes")
            elif s_idx > 1 and compute_text_jaccard(title_txt + " " + " ".join(top_non_group_paras), notes_txt) >= 0.45:
                defects.append("redundant_speaker_notes_repeating_slide")
            if images_found and not re.search(r"(?:Fig(?:ure)?\.?|图|Table|表|Scheme)\s*S?\d+", combined_txt, re.I):
                defects.append("visual_missing_explicit_paper_figure_id")

        lmeta = layout_part_to_meta.get(str(slide.slide_layout.part.partname), {})
        existing_slides.append({
            "slide_number": s_idx,
            "slide_xml_id": sld_ids[s_idx - 1] if s_idx - 1 < len(sld_ids) else s_idx,
            "layout_name": slide.slide_layout.name,
            "layout_index": lmeta.get("layout_index"),
            "master_index": lmeta.get("master_index", 0),
            "title": title_txt,
            "bullets": bullets,
            "table_count": len(tables_found),
            "tables": [t["rows"] for t in tables_found[:4]],
            "table_details": tables_found[:4],
            "chart_count": len(charts_found),
            "charts": charts_found,
            "group_count": len(groups_found),
            "groups": groups_found,
            "image_count": len(images_found),
            "images": images_found,
            "shapes": shape_inventory,
            "speaker_notes": notes_txt,
            "is_sample_placeholder_slide": is_sample,
            "detected_defects": defects,
        })

    return {
        "pptx_path": str(pptx_path),
        "pptx_sha256_16": hashlib.sha256(pptx_path.read_bytes()).hexdigest()[:16] if pptx_path.is_file() else "",
        "slide_width_emu": sw,
        "slide_height_emu": sh,
        "aspect_ratio": ar,
        "aspect_ratio_label": ar_label,
        "master_count": len(prs.slide_masters),
        "layout_count": len(layouts_catalog),
        "theme": theme,
        "masters_themes": masters_themes,
        "layouts": layouts_catalog,
        "existing_slide_count": len(existing_slides),
        "existing_slides": existing_slides,
    }


def _allocate_exact_integer_seconds(slides: list[dict[str, Any]], total_seconds: int) -> list[int]:
    """Deterministically allocate integer speaking seconds across `slides` summing to exact `total_seconds`."""
    n = len(slides)
    if n <= 0:
        return []
    total_seconds = max(n * 10, int(total_seconds))
    weights: list[float] = []
    for idx, s in enumerate(slides, 1):
        role = str(s.get("narrative_role") or "")
        has_vis = bool(s.get("visual")) or str(s.get("operation") or "") in ("keep", "edit_in_place")
        b_cnt = len(s.get("bullets") or [])
        if role == "cover" or idx == 1:
            w = 0.55
        elif role in ("key_results", "ablation_analysis"):
            w = 1.25 + (0.12 if has_vis else 0.0)
        elif role in ("method_overview", "core_mechanism"):
            w = 1.15 + (0.08 if has_vis else 0.0)
        elif role in ("conclusion_takeaways", "limitations_discussion"):
            w = 0.95
        else:
            w = 1.0 + min(0.2, b_cnt * 0.04)
        weights.append(w)

    w_sum = sum(weights) or float(n)
    raw_floats = [max(10.0, (w / w_sum) * total_seconds) for w in weights]
    scale = total_seconds / sum(raw_floats)
    scaled = [rf * scale for rf in raw_floats]
    floors = [max(10, int(math.floor(x))) for x in scaled]
    diff = total_seconds - sum(floors)
    if diff > 0:
        order = sorted(range(n), key=lambda i: (scaled[i] - floors[i], weights[i]), reverse=True)
        for k in range(diff):
            floors[order[k % n]] += 1
    elif diff < 0:
        order = sorted(range(n), key=lambda i: (floors[i] - scaled[i], -floors[i]), reverse=True)
        rem = -diff
        for idx_i in order:
            while rem > 0 and floors[idx_i] > 10:
                floors[idx_i] -= 1
                rem -= 1
    return floors


def load_and_validate_deck_spec(
    spec_input: Path | dict[str, Any],
    constraints: dict[str, Any] | None = None,
    starting_deck_profile: dict[str, Any] | None = None,
    paper_bundle: dict[str, Any] | None = None,
    is_recovery_draft: bool = False,
) -> dict[str, Any]:
    """Single shared plan validator returning normalized spec + JSON-Pointer `blocking`, `warnings`, `actions`."""
    blocking: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    actions: list[str] = []
    constraints = constraints or {}

    if isinstance(spec_input, Path):
        if not spec_input.is_file():
            return {
                "valid": False,
                "normalized_spec": None,
                "blocking": [{"pointer": "", "message": f"Plan file does not exist: {spec_input}"}],
                "warnings": [],
                "actions": ["Create deck_spec.json before invoking build-deck."],
            }
        try:
            raw_spec = json.loads(spec_input.read_text(encoding="utf-8"))
        except Exception as exc:
            return {
                "valid": False,
                "normalized_spec": None,
                "blocking": [{"pointer": "", "message": f"Invalid JSON in plan file: {exc}"}],
                "warnings": [],
                "actions": ["Fix JSON syntax errors in deck_spec.json."],
            }
    else:
        raw_spec = copy.deepcopy(spec_input)

    if not isinstance(raw_spec, dict):
        return {
            "valid": False,
            "normalized_spec": None,
            "blocking": [{"pointer": "", "message": f"deck_spec root must be a JSON object, got {type(raw_spec).__name__}."}],
            "warnings": [],
            "actions": ["Ensure deck_spec.json root is a JSON object with 'slides'."],
        }

    slides_raw = raw_spec.get("slides")
    if not isinstance(slides_raw, list) or len(slides_raw) == 0:
        blocking.append({"pointer": "/slides", "message": "deck_spec.slides must be a non-empty array of slide objects."})
        return {"valid": False, "normalized_spec": None, "blocking": blocking, "warnings": warnings, "actions": ["Populate non-empty 'slides' array."]}

    for i, s_item in enumerate(slides_raw):
        if not isinstance(s_item, dict):
            blocking.append({"pointer": f"/slides/{i}", "message": f"Slide entry must be an object, got {type(s_item).__name__}."})
    if blocking:
        return {"valid": False, "normalized_spec": None, "blocking": blocking, "warnings": warnings, "actions": ["Replace non-object slide entries with valid slide objects."]}

    n_slides = len(slides_raw)
    if "target_slide_count" in raw_spec and raw_spec["target_slide_count"] is not None:
        tsc = raw_spec["target_slide_count"]
        if not _is_strict_int(tsc) or int(tsc) <= 0:
            blocking.append({
                "pointer": "/target_slide_count",
                "message": f"target_slide_count must be a positive integer, got {tsc!r} ({type(tsc).__name__}).",
            })
        elif int(tsc) != n_slides and not is_recovery_draft:
            blocking.append({
                "pointer": "/target_slide_count",
                "message": f"target_slide_count={tsc} disagrees with len(slides)={n_slides}.",
            })
    derived_target_count = n_slides

    # Frozen vs suggested constraint checks
    frozen = constraints.get("frozen") if isinstance(constraints.get("frozen"), dict) else constraints
    exact_c = frozen.get("exact_slide_count")
    lo_c = frozen.get("min_slides")
    hi_c = frozen.get("max_slides")
    for conflict in (constraints.get("conflicts") or []):
        warnings.append({"pointer": "/target_slide_count", "message": f"Input constraint conflict noted: {conflict}"})

    if _is_strict_int(exact_c) and int(exact_c) > 0:
        if n_slides != int(exact_c):
            blocking.append({
                "pointer": "/slides",
                "message": f"Slide count {n_slides} violates frozen exact_slide_count={exact_c}.",
            })
            actions.append(f"Adjust slides array to exact length {exact_c}.")
        else:
            if (_is_strict_int(lo_c) and n_slides < int(lo_c)) or (_is_strict_int(hi_c) and n_slides > int(hi_c)):
                warnings.append({
                    "pointer": "/slides",
                    "message": f"Met frozen exact_slide_count={exact_c}; ignoring conflicting range [{lo_c}, {hi_c}].",
                })
    else:
        if _is_strict_int(lo_c) and n_slides < int(lo_c):
            blocking.append({"pointer": "/slides", "message": f"Slide count {n_slides} is below frozen min_slides={lo_c}."})
        if _is_strict_int(hi_c) and n_slides > int(hi_c):
            blocking.append({"pointer": "/slides", "message": f"Slide count {n_slides} exceeds frozen max_slides={hi_c}."})

    # Duration validation & deterministic integer second allocation
    frozen_dur = frozen.get("duration_minutes")
    raw_dur = raw_spec.get("duration_minutes", frozen_dur)
    if raw_dur is not None:
        if not _is_finite_num(raw_dur) or float(raw_dur) <= 0:
            blocking.append({"pointer": "/duration_minutes", "message": f"duration_minutes must be a positive finite number, got {raw_dur!r}."})
            eff_dur_min = float(frozen_dur) if (_is_finite_num(frozen_dur) and float(frozen_dur) > 0) else float(n_slides)
        else:
            eff_dur_min = float(raw_dur)
    else:
        eff_dur_min = float(n_slides)

    # Known paper documents & colliding visual ID lookup
    known_docs_by_key: dict[str, dict[str, Any]] = {}
    basename_ambiguous: set[str] = set()
    bn_seen: dict[str, int] = {}
    colliding_vis_ids: set[str] = set()
    known_visuals_by_doc: dict[str, set[str]] = {}
    all_known_vis_short: set[str] = set()

    if isinstance(paper_bundle, dict) and paper_bundle.get("documents"):
        for d in paper_bundle["documents"]:
            did = str(d.get("doc_id") or "")
            sp = str(d.get("source_path") or "")
            dl = str(d.get("doc_label") or "")
            bn = Path(sp).name if sp else ""
            if bn:
                bn_seen[bn] = bn_seen.get(bn, 0) + 1
            for k in (did, sp, dl):
                if k:
                    known_docs_by_key[k] = d
            if sp and Path(sp).exists():
                known_docs_by_key[str(Path(sp).resolve())] = d
        for bn, cnt in bn_seen.items():
            if cnt > 1:
                basename_ambiguous.add(bn)
            else:
                for d in paper_bundle["documents"]:
                    sp = str(d.get("source_path") or "")
                    if sp and Path(sp).name == bn:
                        known_docs_by_key[bn] = d
        colliding_vis_ids = {str(x).lower() for x in (paper_bundle.get("narrative_backbone_hints") or {}).get("colliding_visual_ids", [])}
        for v in list(paper_bundle.get("figures", [])) + list(paper_bundle.get("tables", [])) + list(paper_bundle.get("equations", [])):
            vdid = str(v.get("doc_id") or "")
            vshort = str(v.get("id") or v.get("equation_id") or "").lower()
            vscoped = str(v.get("scoped_id") or "").lower()
            if vshort:
                all_known_vis_short.add(vshort)
                known_visuals_by_doc.setdefault(vdid, set()).add(vshort)
            if vscoped:
                all_known_vis_short.add(vscoped)
                known_visuals_by_doc.setdefault(vdid, set()).add(vscoped)

    max_src = int(starting_deck_profile.get("existing_slide_count", 0)) if starting_deck_profile else 0
    src_slides_by_no: dict[int, dict[str, Any]] = {}
    if starting_deck_profile:
        for es in starting_deck_profile.get("existing_slides", []):
            src_slides_by_no[int(es["slide_number"])] = es

    seen_retained_sources: set[int] = set()
    norm_slides: list[dict[str, Any]] = []
    explicit_sec_overrides: dict[int, int] = {}

    for idx, s in enumerate(slides_raw, 1):
        s_ptr = f"/slides/{idx - 1}"
        s_copy = copy.deepcopy(s)

        # Slide ordinal validation
        if "slide_number" in s_copy and s_copy["slide_number"] is not None:
            sn = s_copy["slide_number"]
            if not _is_strict_int(sn) or int(sn) < 1:
                blocking.append({"pointer": f"{s_ptr}/slide_number", "message": f"slide_number must be positive integer, got {sn!r}."})
            elif int(sn) != idx and not is_recovery_draft:
                blocking.append({"pointer": f"{s_ptr}/slide_number", "message": f"slide_number={sn} does not match 1-based position {idx}."})
        s_copy["slide_number"] = idx

        # Operation & source_slide_number validation
        default_op = "add"
        op_raw = s_copy.get("operation")
        if op_raw is None:
            op = default_op
        elif not isinstance(op_raw, str) or op_raw.strip().lower() not in ALLOWED_OPERATIONS:
            blocking.append({"pointer": f"{s_ptr}/operation", "message": f"Unsupported operation {op_raw!r} (allowed: {sorted(ALLOWED_OPERATIONS)})."})
            op = default_op
        else:
            op = op_raw.strip().lower()
        s_copy["operation"] = op

        src_no = s_copy.get("source_slide_number")
        if src_no is not None and not _is_strict_int(src_no):
            blocking.append({"pointer": f"{s_ptr}/source_slide_number", "message": f"source_slide_number must be integer or null, got {src_no!r}."})
        if op in ("keep", "edit_in_place"):
            if starting_deck_profile is None:
                blocking.append({"pointer": f"{s_ptr}/operation", "message": f"operation '{op}' requires a starting_deck_pptx input."})
            elif not _is_strict_int(src_no) or int(src_no) < 1 or int(src_no) > max_src:
                blocking.append({"pointer": f"{s_ptr}/source_slide_number", "message": f"operation '{op}' requires source_slide_number in 1..{max_src}, got {src_no!r}."})
            elif int(src_no) in seen_retained_sources:
                blocking.append({"pointer": f"{s_ptr}/source_slide_number", "message": f"Duplicate retention of source_slide_number={src_no}; use 'split' or 'add' for secondary copies."})
            else:
                seen_retained_sources.add(int(src_no))
                src_diag = src_slides_by_no.get(int(src_no), {})
                valid_shape_ids = {int(sh_i["shape_id"]) for sh_i in src_diag.get("shapes", [])}
                valid_ph_idxs = {int(sh_i["placeholder_idx"]) for sh_i in src_diag.get("shapes", []) if sh_i.get("placeholder_idx") is not None}

                for id_field in ("target_shape_id", "replace_target_shape_id"):
                    if s_copy.get(id_field) is not None:
                        tid = s_copy[id_field]
                        if not _is_strict_int(tid):
                            blocking.append({"pointer": f"{s_ptr}/{id_field}", "message": f"{id_field} must be integer, got {tid!r}."})
                        elif int(tid) not in valid_shape_ids:
                            blocking.append({
                                "pointer": f"{s_ptr}/{id_field}",
                                "message": f"{id_field}={tid} does not exist on starting slide {src_no} (available shape_ids: {sorted(valid_shape_ids)}).",
                            })
                if s_copy.get("target_placeholder_idx") is not None:
                    tph = s_copy["target_placeholder_idx"]
                    if not _is_strict_int(tph):
                        blocking.append({"pointer": f"{s_ptr}/target_placeholder_idx", "message": f"target_placeholder_idx must be integer, got {tph!r}."})
                    elif int(tph) not in valid_ph_idxs:
                        blocking.append({
                            "pointer": f"{s_ptr}/target_placeholder_idx",
                            "message": f"target_placeholder_idx={tph} does not exist on starting slide {src_no} (available placeholder_idxs: {sorted(valid_ph_idxs)}).",
                        })

        # Title validation
        a_title = s_copy.get("assertion_title") if s_copy.get("assertion_title") is not None else s_copy.get("title")
        if op != "keep":
            if not isinstance(a_title, str) or not a_title.strip():
                blocking.append({"pointer": f"{s_ptr}/assertion_title", "message": "Non-empty assertion_title string is required."})
        elif a_title is not None and not isinstance(a_title, str):
            blocking.append({"pointer": f"{s_ptr}/assertion_title", "message": "assertion_title must be a string."})

        # Bullets validation
        if "bullets" in s_copy and s_copy["bullets"] is not None:
            b_list = s_copy["bullets"]
            if not isinstance(b_list, list):
                blocking.append({"pointer": f"{s_ptr}/bullets", "message": f"bullets must be a list, got {type(b_list).__name__}."})
            else:
                for bi, b_it in enumerate(b_list):
                    if isinstance(b_it, str):
                        continue
                    if isinstance(b_it, dict) and isinstance(b_it.get("text"), str):
                        lv = b_it.get("level", 0)
                        if not _is_strict_int(lv) or int(lv) < 0 or int(lv) > 2:
                            blocking.append({"pointer": f"{s_ptr}/bullets/{bi}/level", "message": f"bullet level must be integer 0..2, got {lv!r}."})
                    else:
                        blocking.append({"pointer": f"{s_ptr}/bullets/{bi}", "message": "bullet must be string or {'text': str, 'level': 0..2}."})
        else:
            s_copy["bullets"] = []

        if "clear_bullets" in s_copy and s_copy["clear_bullets"] is not None and not isinstance(s_copy["clear_bullets"], bool):
            blocking.append({"pointer": f"{s_ptr}/clear_bullets", "message": "clear_bullets must be boolean."})

        # Allocated seconds validation
        if "allocated_seconds" in s_copy and s_copy["allocated_seconds"] is not None:
            asec = s_copy["allocated_seconds"]
            if not _is_finite_num(asec) or float(asec) < 10.0:
                blocking.append({"pointer": f"{s_ptr}/allocated_seconds", "message": f"allocated_seconds must be finite number >= 10, got {asec!r}."})
            else:
                explicit_sec_overrides[idx - 1] = int(round(float(asec)))

        # Evidence links validation
        ev_links = s_copy.get("evidence_links")
        slide_doc_ids: list[str] = []
        if not isinstance(ev_links, list) or len(ev_links) == 0:
            if not is_recovery_draft:
                blocking.append({"pointer": f"{s_ptr}/evidence_links", "message": "Each slide must provide at least one evidence_link locator."})
            s_copy["evidence_links"] = []
        else:
            for ei, ev in enumerate(ev_links):
                e_ptr = f"{s_ptr}/evidence_links/{ei}"
                if not isinstance(ev, dict):
                    blocking.append({"pointer": e_ptr, "message": "evidence_link must be an object."})
                    continue
                pg = ev.get("page")
                if not _is_strict_int(pg) or int(pg) < 1:
                    blocking.append({"pointer": f"{e_ptr}/page", "message": f"page must be positive integer, got {pg!r}."})
                sf = str(ev.get("source_file") or ev.get("doc_id") or "").strip()
                if known_docs_by_key and sf:
                    sf_norm = str(Path(sf).resolve()) if Path(sf).exists() else sf
                    matched_d = known_docs_by_key.get(sf_norm) or known_docs_by_key.get(sf)
                    if matched_d is None and Path(sf).name in basename_ambiguous:
                        blocking.append({
                            "pointer": f"{e_ptr}/source_file",
                            "message": f"Ambiguous basename '{Path(sf).name}' matches multiple documents; specify full path or doc_id.",
                        })
                    elif matched_d is None and not is_recovery_draft:
                        blocking.append({
                            "pointer": f"{e_ptr}/source_file",
                            "message": f"Unknown source_file '{sf}' not in extracted paper bundle.",
                        })
                    elif matched_d is not None:
                        slide_doc_ids.append(str(matched_d.get("doc_id") or ""))
                        p_lim = int(matched_d.get("page_count") or 1)
                        if _is_strict_int(pg) and int(pg) > p_lim and matched_d.get("status") in ("ok", "partial_scanned"):
                            blocking.append({
                                "pointer": f"{e_ptr}/page",
                                "message": f"page={pg} exceeds page_count={p_lim} of '{matched_d.get('doc_label')}'.",
                            })

        # Visual shape & multi-document disambiguation validation
        vis = s_copy.get("visual")
        if vis is not None:
            if not isinstance(vis, dict):
                blocking.append({"pointer": f"{s_ptr}/visual", "message": f"visual must be an object or null, got {type(vis).__name__}."})
            else:
                v_act = str(vis.get("action") or s_copy.get("visual_action") or "add").lower()
                if op == "edit_in_place" and v_act == "replace":
                    rep_id = vis.get("replace_target_shape_id") if vis.get("replace_target_shape_id") is not None else s_copy.get("replace_target_shape_id")
                    if rep_id is None:
                        blocking.append({
                            "pointer": f"{s_ptr}/visual",
                            "message": "Visual replacement on edit_in_place requires explicit 'replace_target_shape_id'.",
                        })
                    elif _is_strict_int(src_no) and int(src_no) in src_slides_by_no:
                        v_sids = {int(x["shape_id"]) for x in src_slides_by_no[int(src_no)].get("shapes", [])}
                        if not _is_strict_int(rep_id) or int(rep_id) not in v_sids:
                            blocking.append({
                                "pointer": f"{s_ptr}/visual/replace_target_shape_id",
                                "message": f"replace_target_shape_id={rep_id!r} not found on starting slide {src_no}.",
                            })
                vid = str(vis.get("visual_id") or vis.get("figure_id") or vis.get("table_id") or "").strip()
                v_doc = str(vis.get("doc_id") or vis.get("source_file") or "").strip()
                img_p = str(vis.get("image_path") or "").strip()
                t_rows = vis.get("table_rows") or vis.get("rows")
                if t_rows is not None:
                    if not isinstance(t_rows, list) or not t_rows or not all(isinstance(r, list) for r in t_rows):
                        blocking.append({"pointer": f"{s_ptr}/visual/table_rows", "message": "table_rows must be a non-empty 2D array."})
                if img_p and not Path(img_p).is_file() and not vid and not t_rows:
                    blocking.append({"pointer": f"{s_ptr}/visual/image_path", "message": f"Explicit visual image_path not found: '{img_p}'."})
                if vid and "::" not in vid and vid.lower() in colliding_vis_ids and not v_doc:
                    distinct_slide_docs = set(d for d in slide_doc_ids if d)
                    if len(distinct_slide_docs) != 1:
                        blocking.append({
                            "pointer": f"{s_ptr}/visual/visual_id",
                            "message": f"Visual ID '{vid}' exists in multiple documents; qualify as 'doc_XX::{vid}' or set visual.doc_id.",
                        })

        norm_slides.append(s_copy)

    # Apply deterministic integer second allocation & check total against frozen duration
    target_total_sec = max(n_slides * 10, int(round(eff_dur_min * 60.0)))
    default_secs = _allocate_exact_integer_seconds(norm_slides, target_total_sec)
    if len(explicit_sec_overrides) == n_slides:
        final_secs = [explicit_sec_overrides[i] for i in range(n_slides)]
    elif not explicit_sec_overrides:
        final_secs = default_secs
    else:
        # Honor explicit overrides and distribute remaining budget deterministically across unspecified slides
        pinned_sum = sum(explicit_sec_overrides.values())
        unpinned_indices = [i for i in range(n_slides) if i not in explicit_sec_overrides]
        rem_sec = max(len(unpinned_indices) * 10, target_total_sec - pinned_sum)
        sub_alloc = _allocate_exact_integer_seconds([norm_slides[i] for i in unpinned_indices], rem_sec)
        final_secs = list(default_secs)
        for idx_k, val_s in explicit_sec_overrides.items():
            final_secs[idx_k] = val_s
        for pos, orig_i in enumerate(unpinned_indices):
            final_secs[orig_i] = sub_alloc[pos]

    for i, s_obj in enumerate(norm_slides):
        s_obj["allocated_seconds"] = int(final_secs[i])

    if _is_finite_num(frozen_dur) and float(frozen_dur) > 0:
        frozen_sec = float(frozen_dur) * 60.0
        actual_sec = float(sum(final_secs))
        if actual_sec < 0.80 * frozen_sec or actual_sec > 1.15 * frozen_sec:
            blocking.append({
                "pointer": "/duration_minutes",
                "message": f"Allocated speaking time {actual_sec / 60.0:.2f} min violates frozen duration {frozen_dur} min ([80%, 115%]).",
            })

    norm_spec = copy.deepcopy(raw_spec)
    norm_spec["target_slide_count"] = derived_target_count
    norm_spec["duration_minutes"] = round(sum(final_secs) / 60.0, 2) if raw_dur is None else eff_dur_min
    norm_spec["slides"] = norm_slides

    return {
        "valid": len(blocking) == 0,
        "normalized_spec": norm_spec if len(blocking) == 0 else None,
        "blocking": blocking,
        "warnings": warnings,
        "actions": actions,
    }


def validate_deck_spec_against_constraints(
    deck_spec: dict[str, Any],
    constraints: dict[str, Any] | None = None,
    starting_deck_profile: dict[str, Any] | None = None,
    paper_bundle: dict[str, Any] | None = None,
) -> list[str]:
    """Compatibility wrapper returning formatted blocking error strings with JSON Pointers."""
    rep = load_and_validate_deck_spec(
        deck_spec,
        constraints=constraints,
        starting_deck_profile=starting_deck_profile,
        paper_bundle=paper_bundle,
    )
    return [f"{b['pointer'] or '<root>'}: {b['message']}" for b in rep["blocking"]]


def _purge_stale_slide_id_references(prs: Presentation) -> None:
    """Clean stale slide references from custom shows, presentation `<p:showPr>`, and sections while keeping slide order."""
    ordered_ids = [str(el.get("id")) for el in prs.slides._sldIdLst if el.get("id")]
    ordered_rids = [str(el.rId) for el in prs.slides._sldIdLst]
    active_ids = set(ordered_ids)
    active_rids = set(ordered_rids)
    rid_rank = {rid: i for i, rid in enumerate(ordered_rids)}
    id_rank = {sid: i for i, sid in enumerate(ordered_ids)}

    pres_el = prs._element
    surviving_cust_ids: set[str] = set()
    for cust_lst in list(pres_el.findall(qn("p:custShowLst"))):
        for cust in list(cust_lst):
            sld_lst = cust.find(qn("p:sldLst"))
            if sld_lst is not None:
                kept_els = []
                for s_el in list(sld_lst):
                    rid = s_el.get(qn("r:id"))
                    sld_lst.remove(s_el)
                    if rid in active_rids:
                        kept_els.append(s_el)
                if kept_els:
                    kept_els.sort(key=lambda e: rid_rank.get(str(e.get(qn("r:id"))), 9999))
                    for e in kept_els:
                        sld_lst.append(e)
                    if cust.get("id") is not None:
                        surviving_cust_ids.add(str(cust.get("id")))
                else:
                    cust_lst.remove(cust)
        if len(cust_lst) == 0:
            pres_el.remove(cust_lst)

    # Clean `<p:showPr>` if it selected a custom show that no longer exists!
    for show_pr in list(pres_el.findall(qn("p:showPr"))):
        for cs_ref in list(show_pr.findall(qn("p:custShow"))):
            if str(cs_ref.get("id") or "") not in surviving_cust_ids:
                show_pr.remove(cs_ref)

    for ext_lst in list(pres_el.findall(qn("p:extLst"))):
        for ext in list(ext_lst):
            for sec_lst in list(ext):
                if sec_lst.tag.endswith("sectionLst"):
                    for sec in list(sec_lst):
                        for sld_id_lst in list(sec):
                            if sld_id_lst.tag.endswith("sldIdLst"):
                                kept_s = []
                                for s_el in list(sld_id_lst):
                                    sid = str(s_el.get("id"))
                                    sld_id_lst.remove(s_el)
                                    if sid in active_ids:
                                        kept_s.append(s_el)
                                if kept_s:
                                    kept_s.sort(key=lambda e: id_rank.get(str(e.get("id")), 9999))
                                    for e in kept_s:
                                        sld_id_lst.append(e)
                                else:
                                    sec_lst.remove(sec)
                    if len(sec_lst) == 0:
                        ext.remove(sec_lst)


def _clean_all_slides_preserving_masters(prs: Presentation, keep_indices_1based: set[int] | None = None) -> int:
    sld_id_lst = prs.slides._sldIdLst
    keep_set = keep_indices_1based or set()
    removed = 0
    for idx_1, sld_id in enumerate(list(sld_id_lst), 1):
        if idx_1 in keep_set:
            continue
        r_id = sld_id.rId
        prs.part.drop_rel(r_id)
        sld_id_lst.remove(sld_id)
        removed += 1
    _purge_stale_slide_id_references(prs)
    return removed


def _create_fallback_academic_widescreen_prs() -> Presentation:
    prs = Presentation()
    old_w = int(prs.slide_width)
    new_w = int(Inches(13.333))
    new_h = int(Inches(7.5))
    sx = float(new_w) / max(1.0, float(old_w))
    prs.slide_width = new_w
    prs.slide_height = new_h
    for master in prs.slide_masters:
        for mph in master.placeholders:
            if mph._element.spPr.xfrm is not None:
                mx, my, mw, mh = int(mph.left or 0), int(mph.top or 0), int(mph.width or 0), int(mph.height or 0)
                mph.left, mph.top, mph.width, mph.height = int(mx * sx), my, int(mw * sx), mh
    for layout in prs.slide_layouts:
        for ph in layout.placeholders:
            if ph._element.spPr.xfrm is not None:
                px, py, pw, ph_h = resolve_shape_bbox(ph, layout, old_w, new_h)
                ph.left, ph.top, ph.width, ph.height = int(px * sx), py, int(pw * sx), ph_h
    return prs


def _set_ea_fallback_font(run: Any, ea_font: str = "Noto Sans CJK SC", latin_font: str | None = None) -> None:
    rPr = run._r.get_or_add_rPr()
    if latin_font:
        run.font.name = latin_font
    ea = rPr.find(qn("a:ea"))
    if ea is None:
        ea = etree.SubElement(rPr, qn("a:ea"))
    if not ea.get("typeface"):
        ea.set("typeface", ea_font)


def _hex_to_rgb(hex_str: str | None, default: tuple[int, int, int]) -> RGBColor:
    if hex_str and re.fullmatch(r"[0-9A-Fa-f]{6}", hex_str.strip("#")):
        h = hex_str.strip("#")
        return RGBColor(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    return RGBColor(*default)


def _select_layout_for_slide(
    all_layouts_flat: list[Any],
    layouts_meta: list[dict[str, Any]],
    role: str,
    has_visual: bool,
    layout_pref: Any = None,
    required_body_count: int = 1,
    preferred_master_idx: int | None = None,
    title_text: str = "",
) -> tuple[Any, dict[str, Any]]:
    """Select the best layout across all masters by capacity, placeholder roles, and title fit."""
    if _is_strict_int(layout_pref) and 0 <= int(layout_pref) < len(all_layouts_flat):
        idx = int(layout_pref)
        return all_layouts_flat[idx], layouts_meta[idx]

    if isinstance(layout_pref, str) and layout_pref.strip():
        lp = layout_pref.strip()
        m_scoped = re.match(r"^(\d+)\s*:\s*(.+)$", lp)
        if m_scoped:
            req_m_idx = int(m_scoped.group(1))
            req_name = m_scoped.group(2).strip().lower()
            exact_matches = [
                lm for lm in layouts_meta
                if lm["master_index"] == req_m_idx and (lm["name"].lower() == req_name or lm["semantic_category"] == req_name)
            ]
        else:
            lp_low = lp.lower()
            exact_matches = [
                lm for lm in layouts_meta
                if lm["name"].lower() == lp_low or lm["semantic_category"] == lp_low
            ]
        if exact_matches:
            # Disambiguate colliding layout names across masters by capacity & master preference!
            exact_matches.sort(
                key=lambda m: (
                    1 if (preferred_master_idx is not None and m["master_index"] == preferred_master_idx) else 0,
                    1 if (has_visual and (m["picture_idxs"] or len(m["content_idxs"]) >= 2)) else 0,
                    len(m["content_idxs"]) >= required_body_count,
                    m["content_capacity_area"],
                ),
                reverse=True,
            )
            best_m = exact_matches[0]
            return all_layouts_flat[best_m["layout_index"]], best_m

    if role == "cover":
        cat_order = ("title_cover", "section_header", "title_and_content", "title_only")
    elif required_body_count >= 2 and not has_visual:
        cat_order = ("two_column", "multi_box", "title_and_content", "title_only", "blank")
    elif has_visual and role == "key_results":
        # Give primary empirical results figure-dominant layouts first!
        cat_order = ("picture_with_caption", "two_column", "title_and_content", "multi_box", "title_only", "blank")
    elif has_visual:
        cat_order = ("two_column", "picture_with_caption", "title_and_content", "multi_box", "title_only", "blank")
    else:
        cat_order = ("title_and_content", "two_column", "section_header", "title_only", "blank")

    title_em = estimate_text_units(title_text) if title_text else 12.0
    for cat in cat_order:
        cands = [lm for lm in layouts_meta if lm["semantic_category"] == cat]
        if cands:
            cands.sort(
                key=lambda m: (
                    1 if (preferred_master_idx is not None and m["master_index"] == preferred_master_idx) else 0,
                    1 if (estimate_required_height_emu([(title_text or "Title", 0)], m["title_width_emu"], 20.0, 1.15, 2.0) <= int(m["title_height_emu"] * 1.05)) else 0,
                    m["content_capacity_area"],
                    -abs(title_em - 20.0),
                ),
                reverse=True,
            )
            best = cands[0]
            return all_layouts_flat[best["layout_index"]], best

    return all_layouts_flat[0], layouts_meta[0]


def _get_slide_placeholder_by_idx(slide: Any, idx: int) -> Any | None:
    try:
        return slide.placeholders[idx]
    except KeyError:
        for ph in slide.placeholders:
            if int(ph.placeholder_format.idx) == idx:
                return ph
    return None


def _populate_text_frame(
    tf: Any,
    paragraphs: list[tuple[str, int]],
    font_pt: float,
    ea_font: str,
    latin_font: str | None = None,
    bold_first: bool = False,
    color_rgb: RGBColor | None = None,
    space_after_pt: float = 5.0,
    line_spacing: float = 1.22,
    align: Any = None,
    min_pt_floor: float = 14.0,
) -> None:
    tf.clear()
    tf.word_wrap = True
    for i, (txt, lvl) in enumerate(paragraphs):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.level = max(0, min(2, int(lvl)))
        p.space_after = Pt(space_after_pt)
        p.line_spacing = line_spacing
        if align is not None:
            p.alignment = align
        run = p.add_run()
        run.text = txt
        this_pt = max(min_pt_floor, font_pt - (1.5 if lvl > 0 else 0.0))
        run.font.size = Pt(this_pt)
        if bold_first and i == 0:
            run.font.bold = True
        if color_rgb is not None:
            run.font.color.rgb = color_rgb
        _set_ea_fallback_font(run, ea_font=ea_font, latin_font=latin_font)


def _copy_paragraphs_with_runs(src_tf: Any, dst_tf: Any, default_ea_font: str) -> None:
    """Copy paragraphs preserving level, alignment, and run-level bold/italic/size/color/font properties."""
    dst_tf.clear()
    dst_tf.word_wrap = True
    src_paras = [p for p in src_tf.paragraphs if p.text.strip()]
    for i, sp in enumerate(src_paras):
        dp = dst_tf.paragraphs[0] if i == 0 else dst_tf.add_paragraph()
        dp.level = int(sp.level or 0)
        if sp.alignment is not None:
            dp.alignment = sp.alignment
        if sp.line_spacing is not None:
            dp.line_spacing = sp.line_spacing
        if sp.space_after is not None:
            dp.space_after = sp.space_after
        if sp.runs:
            for sr in sp.runs:
                if not sr.text:
                    continue
                dr = dp.add_run()
                dr.text = sr.text
                if sr.font.bold is not None:
                    dr.font.bold = sr.font.bold
                if sr.font.italic is not None:
                    dr.font.italic = sr.font.italic
                if sr.font.underline is not None:
                    dr.font.underline = sr.font.underline
                if sr.font.size is not None:
                    dr.font.size = sr.font.size
                if sr.font.name:
                    dr.font.name = sr.font.name
                try:
                    if sr.font.color and sr.font.color.type is not None and sr.font.color.rgb is not None:
                        dr.font.color.rgb = sr.font.color.rgb
                except Exception:
                    pass
                sr_rpr = sr._r.find(qn("a:rPr"))
                sr_ea = sr_rpr.find(qn("a:ea")) if sr_rpr is not None else None
                ea_tf = (sr_ea.get("typeface") if sr_ea is not None else None) or default_ea_font
                _set_ea_fallback_font(dr, ea_font=ea_tf)
        else:
            dr = dp.add_run()
            dr.text = sp.text.strip()
            _set_ea_fallback_font(dr, ea_font=default_ea_font)


def _place_aspect_locked_image(
    slide: Any,
    img_path: Path,
    box_left: int,
    box_top: int,
    box_w: int,
    box_h: int,
    pic_placeholder: Any | None = None,
) -> dict[str, Any]:
    with Image.open(img_path) as im:
        w_px, h_px = im.size
    if w_px <= 0 or h_px <= 0:
        raise ValueError(f"Invalid image dimensions for {img_path}: {w_px}x{h_px}")

    box_w = max(int(Pt(36)), int(box_w))
    box_h = max(int(Pt(36)), int(box_h))
    scale = min(float(box_w) / float(w_px), float(box_h) / float(h_px))
    placed_w = max(1, int(round(w_px * scale)))
    placed_h = max(1, int(round(h_px * scale)))
    placed_left = int(box_left + (box_w - placed_w) // 2)
    placed_top = int(box_top + (box_h - placed_h) // 2)

    used_placeholder = False
    pic = None
    if pic_placeholder is not None and hasattr(pic_placeholder, "insert_picture"):
        try:
            pic = pic_placeholder.insert_picture(str(img_path))
            pic.crop_left = 0.0
            pic.crop_right = 0.0
            pic.crop_top = 0.0
            pic.crop_bottom = 0.0
            pic.left = placed_left
            pic.top = placed_top
            pic.width = placed_w
            pic.height = placed_h
            used_placeholder = True
        except Exception:
            used_placeholder = False

    if not used_placeholder or pic is None:
        pic = slide.shapes.add_picture(str(img_path), placed_left, placed_top, width=placed_w, height=placed_h)

    native_ar = w_px / h_px
    placed_ar = placed_w / placed_h
    distortion = abs(placed_ar - native_ar) / max(1e-6, native_ar)
    return {
        "shape_id": int(getattr(pic, "shape_id", 0)),
        "image_path": str(img_path),
        "native_px": [w_px, h_px],
        "placed_emu": [placed_left, placed_top, placed_w, placed_h],
        "aspect_ratio_distortion": round(distortion, 5),
        "used_picture_placeholder": used_placeholder,
    }


def _place_native_editable_table(
    slide: Any,
    rows_data: list[list[str]],
    box_left: int,
    box_top: int,
    box_w: int,
    box_h: int,
    header_rgb: RGBColor,
    ea_font: str,
    latin_font: str | None,
    table_placeholder: Any | None = None,
) -> dict[str, Any]:
    """Place a native editable PowerPoint table with content-weighted column widths and per-cell height fit."""
    total_src_rows = len(rows_data)
    total_src_cols = max((len(r) for r in rows_data), default=1)
    row_excerpted = False
    col_excerpted = False
    cell_excerpted = False

    active_rows = [[str(c) for c in r] for r in rows_data]
    max_cols = 7
    if total_src_cols > max_cols:
        col_excerpted = True
        active_rows = [
            r[: max_cols - 1] + [f"… (+{total_src_cols - max_cols + 1} cols)" if r_i == 0 else "…"]
            for r_i, r in enumerate(active_rows)
        ]
    n_cols = min(max_cols, total_src_cols)

    max_rows = 9
    if total_src_rows > max_rows:
        row_excerpted = True
        # Always preserve header row (0), control/first rows, and last (often Ours) row!
        kept_top = active_rows[: max_rows - 2]
        last_row = active_rows[-1]
        marker_row = [f"… (Excerpt: {max_rows - 1}/{total_src_rows} rows; see paper)"] + ["…"] * max(0, n_cols - 1)
        active_rows = kept_top + [marker_row, last_row]
    n_rows = len(active_rows)

    # Weight column widths proportionally to measured em length across rows (bounded cleanly)
    col_weights: list[float] = []
    for c_i in range(n_cols):
        max_em = max(
            (estimate_text_units(str(r[c_i])[:60]) for r in active_rows if c_i < len(r)),
            default=4.0,
        )
        col_weights.append(max(3.5, min(26.0, max_em + 1.5)))
    w_sum = sum(col_weights) or float(n_cols)
    col_widths = [max(int(box_w * 0.09), int(round(box_w * (w / w_sum)))) for w in col_weights]
    diff_w = box_w - sum(col_widths)
    biggest_col = max(range(n_cols), key=lambda i: col_widths[i])
    col_widths[biggest_col] = max(int(Pt(28)), col_widths[biggest_col] + diff_w)

    # Choose table font size that fits per-cell wrapped heights inside `box_h`
    cand_pts = [12.5, 11.5, 10.5, 10.0]
    chosen_pt = 10.0
    row_heights: list[int] = [int(Pt(24))] * n_rows
    for f_pt in cand_pts:
        est_rhs: list[int] = []
        for r_i in range(n_rows):
            max_lines = 1
            for c_i in range(n_cols):
                val = active_rows[r_i][c_i] if c_i < len(active_rows[r_i]) else ""
                usable_pt = max(18.0, (col_widths[c_i] - int(Pt(10))) / EMU_PER_PT)
                cap_em = max(2.0, usable_pt / f_pt)
                n_ln = max(1, int(math.ceil(estimate_text_units(val[:95]) / cap_em)))
                max_lines = max(max_lines, n_ln)
            est_rhs.append(int((max_lines * f_pt * 1.25 + 8.0) * EMU_PER_PT))
        if sum(est_rhs) <= box_h:
            chosen_pt = f_pt
            row_heights = est_rhs
            break
        row_heights = est_rhs

    total_h = sum(row_heights)
    if total_h > box_h and total_h > 0:
        ratio = box_h / float(total_h)
        row_heights = [max(int(Pt(16)), int(rh * ratio)) for rh in row_heights]
        total_h = min(box_h, sum(row_heights))

    top_centered = box_top + max(0, (box_h - total_h) // 4)
    tbl_shape = None
    if table_placeholder is not None and hasattr(table_placeholder, "insert_table"):
        try:
            tbl_shape = table_placeholder.insert_table(n_rows, n_cols)
            tbl_shape.left, tbl_shape.top, tbl_shape.width, tbl_shape.height = box_left, top_centered, box_w, total_h
        except Exception:
            tbl_shape = None
    if tbl_shape is None:
        tbl_shape = slide.shapes.add_table(n_rows, n_cols, box_left, top_centered, box_w, total_h)
    tbl = tbl_shape.table

    for c_i, cw in enumerate(col_widths):
        tbl.columns[c_i].width = cw
    for r_i, rh in enumerate(row_heights):
        tbl.rows[r_i].height = rh

    stripe_rgb = RGBColor(244, 247, 251)
    white_rgb = RGBColor(255, 255, 255)
    dark_txt = RGBColor(28, 37, 54)

    for r_idx in range(n_rows):
        row_vals = active_rows[r_idx]
        for c_idx in range(n_cols):
            val = str(row_vals[c_idx]) if c_idx < len(row_vals) else ""
            if len(val) > 95:
                val = val[:91] + " …"
                cell_excerpted = True
            cell = tbl.cell(r_idx, c_idx)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.fill.solid()
            if r_idx == 0:
                cell.fill.fore_color.rgb = header_rgb
            else:
                cell.fill.fore_color.rgb = stripe_rgb if (r_idx % 2 == 1) else white_rgb
            tf = cell.text_frame
            tf.clear()
            tf.word_wrap = True
            p = tf.paragraphs[0]
            p.alignment = PP_ALIGN.CENTER if c_idx > 0 else PP_ALIGN.LEFT
            run = p.add_run()
            run.text = val
            run.font.size = Pt(chosen_pt)
            run.font.bold = (r_idx == 0)
            run.font.color.rgb = white_rgb if r_idx == 0 else dark_txt
            _set_ea_fallback_font(run, ea_font=ea_font, latin_font=latin_font)

    excerpt_applied = row_excerpted or col_excerpted or cell_excerpted
    return {
        "shape_id": int(getattr(tbl_shape, "shape_id", 0)),
        "rows": n_rows,
        "cols": n_cols,
        "source_rows": total_src_rows,
        "source_cols": total_src_cols,
        "placed_emu": [box_left, top_centered, box_w, total_h],
        "font_pt": chosen_pt,
        "excerpt_applied": excerpt_applied,
        "excerpt_details": {
            "row_excerpted": row_excerpted,
            "col_excerpted": col_excerpted,
            "cell_excerpted": cell_excerpted,
        },
    }


def _format_evidence_badge(evidence_kind: str, lang_is_zh: bool) -> str:
    if evidence_kind == "schematic_conceptual":
        return "[方法/机理示意图]" if lang_is_zh else "[Method Schematic]"
    if evidence_kind == "prior_work_baseline":
        return "[文献基线对照]" if lang_is_zh else "[Cited Prior Work]"
    if evidence_kind == "equation_formulation":
        return "[核心公式推导]" if lang_is_zh else "[Core Formulation]"
    if evidence_kind == "mixed_comparison":
        return "[基线与本文对比]" if lang_is_zh else "[Comparative Data]"
    if evidence_kind == "setup_or_taxonomy":
        return "[实验配置/分类表]" if lang_is_zh else "[Setup / Taxonomy]"
    if evidence_kind == "experimental_data":
        return "[论文实测数据]" if lang_is_zh else "[Empirical Data]"
    return "[原文图表引用]" if lang_is_zh else "[Source Visual]"


def _normalize_bullets(raw_bullets: list[Any], lang_is_zh: bool) -> tuple[list[tuple[str, int]], list[str]]:
    """Normalize bullets into `(text, level)` WITHOUT stripping minus signs on negative numbers (`-12 ms`)."""
    out: list[tuple[str, int]] = []
    trim_notes: list[str] = []
    top_count = 0

    for item in raw_bullets:
        if isinstance(item, dict):
            txt = str(item.get("text", "")).strip()
            lvl = int(item.get("level", 0))
        else:
            raw_s = str(item)
            lvl = 1 if raw_s.startswith(("  - ", "  * ", "  •", "└", "▸")) else 0
            txt = raw_s.strip()
        # CRITICAL: Only strip leading ASCII `-` when followed by whitespace so `-12 ms` and `-3.4e-4` stay intact!
        txt = re.sub(r"^(?:[•▪▸*]\s+|•|▪|▸|-\s+)", "", txt).strip()
        if not txt:
            continue
        if lvl == 0:
            if top_count >= 4:
                trim_notes.append(f"Moved excess top-level bullet (>4) to speaker notes context: '{txt[:40]}'")
                continue
            top_count += 1
        if len(out) >= 6:
            break

        stats = count_cjk_and_words(txt)
        if lang_is_zh and stats["cjk_chars"] > 74:
            # Split only if no qualifying condition (`n =`, `p <`, `±`, `CI`) is lost in the second clause
            clauses = re.split(r"[；;。]", txt)
            compact = clauses[0].strip()
            tail = " ".join(clauses[1:])
            has_qualifier_in_tail = bool(re.search(r"(?:\bn\s*=|\bp\s*[<≤=]|±|CI|仅限|条件|前提|under|when|only)", tail, re.I))
            if len(compact) >= 16 and not has_qualifier_in_tail:
                trim_notes.append(f"Condensed long bullet ({stats['cjk_chars']} CJK chars -> {len(compact)} chars).")
                txt = compact
        elif not lang_is_zh and stats["en_words"] > 34:
            clauses = re.split(r"[;.]\s+", txt)
            tail = " ".join(clauses[1:])
            has_qualifier_in_tail = bool(re.search(r"(?:\bn\s*=|\bp\s*[<≤=]|±|CI|under|when|assuming|limited to)", tail, re.I))
            if len(clauses[0].split()) >= 9 and not has_qualifier_in_tail:
                trim_notes.append(f"Condensed long bullet ({stats['en_words']} words).")
                txt = clauses[0].strip()

        out.append((txt, lvl))
    return out, trim_notes


def find_repeated_bullet_lines(slide_lines: list[str], notes_text: str) -> list[str]:
    """Detect full on-slide bullet lines repeated verbatim or near-verbatim (`Jaccard >= 0.72`) in notes."""
    repeated: list[str] = []
    notes_low = re.sub(r"\s+", " ", notes_text.lower()).strip()
    note_segments = [seg.strip() for seg in re.split(r"[\n。！？.!?；;]+", notes_text) if len(seg.strip()) >= 12]
    for bl in slide_lines:
        b_clean = bl.strip()
        if len(b_clean) < 12:
            continue
        if b_clean.lower() in notes_low:
            repeated.append(b_clean[:48])
            continue
        for seg in note_segments:
            if compute_text_jaccard(b_clean, seg) >= 0.72:
                repeated.append(b_clean[:48])
                break
    return repeated


def _compose_speaker_notes(
    slide_spec: dict[str, Any],
    slide_text_for_overlap: str,
    bullet_lines: list[str],
    has_visual: bool,
    lang_is_zh: bool,
    allocated_seconds: int = 60,
) -> str:
    """Compose timed, source-linked oral notes while preserving useful authored explanations."""
    raw_notes = slide_spec.get("speaker_notes")
    hook = ""
    walk = ""
    qa = ""
    if isinstance(raw_notes, dict):
        hook = str(raw_notes.get("transition_hook") or raw_notes.get("hook") or "").strip()
        walk = str(raw_notes.get("core_explanation") or raw_notes.get("walkthrough") or "").strip()
        qa = str(raw_notes.get("qa_backup") or raw_notes.get("backup") or "").strip()
    elif isinstance(raw_notes, str) and raw_notes.strip():
        walk = raw_notes.strip()

    def _strip_only_verbatim_sentences(paragraph_txt: str) -> str:
        if not paragraph_txt or not find_repeated_bullet_lines(bullet_lines, paragraph_txt):
            return paragraph_txt
        sents = _split_notes_sentences(paragraph_txt)
        kept = [s for s in sents if not find_repeated_bullet_lines(bullet_lines, s)]
        return " ".join(kept).strip()

    def _split_notes_sentences(t: str) -> list[str]:
        parts = re.split(r"(?<=[。！？!?])\s*|(?<=\.)\s+(?=[A-Z\u3400-\u9fff])", t)
        return [p.strip() for p in parts if p.strip()]

    hook = _strip_only_verbatim_sentences(hook)
    walk = _strip_only_verbatim_sentences(walk)
    qa = _strip_only_verbatim_sentences(qa)

    ev_links = [e for e in (slide_spec.get("evidence_links") or []) if isinstance(e, dict)]
    loc_parts: list[str] = []
    for e in ev_links[:3]:
        sec_s = str(e.get("section") or "").strip()
        pg_s = str(e.get("page") or "?")
        ft_s = str(e.get("figure_or_table_id") or "").strip()
        suffix = f" {ft_s}" if ft_s else ""
        loc_parts.append(f"{sec_s} (p.{pg_s}{suffix})".strip())
    loc_str = ", ".join(loc_parts) or ("原论文对应章节" if lang_is_zh else "source paper section")
    role = str(slide_spec.get("narrative_role") or "content")
    unc = str(slide_spec.get("uncertainty_notes") or "").strip()
    vis_obj = slide_spec.get("visual") if isinstance(slide_spec.get("visual"), dict) else None
    vis_label = str((vis_obj or {}).get("visual_id") or "").strip()

    # Distinguish a diagram from a measurement. A locator is a way to re-read the
    # source, never a reason to assert causality or superiority.
    chinese = {
        "cover":("先说明要解决的问题，再看论文用什么材料回答。","听完报告后，可以回到原文核对研究对象、比较条件和结论的适用范围。"),
        "problem_motivation":("这项研究从什么限制出发？","先区分作者要解决的问题和文献里已有的结果。引用前人工作时保留原文的归属和比较对象。"),
        "method_overview":("作者怎样把问题拆成可以检验的步骤？","用方法部分说明输入、处理和输出各是什么，再把其中能直接测量的量带到实验设置。"),
        "experimental_setup":("要读懂后面的比较，先看哪些条件保持一致。","把研究对象、样本单位和对照条件交代清楚。若两项结果的统计口径不同，就分开说明。"),
        "key_results":("这组证据具体支持什么判断？","先定位比较对象与计量单位，再读各自的结果和不确定性。图中没有注明的误差定义需要回到正文查证。"),
        "ablation_analysis":("改变哪个条件后，观察到了什么差异？","把调整项和保留项分开说明。只讨论论文实际做过的比较，不把单次差异推广到所有情形。"),
        "limitations_discussion":("在哪些条件下，这些结果还需要重新检验？","把作者已经观察到的限制与尚未测试的场景分开，说明外推需要补充哪些证据。"),
        "conclusion_takeaways":("回到开头的研究问题，哪些判断有直接证据？","给出论文支持的最窄结论。听众若要应用这项结果，先检查自己的条件是否落在原文的研究范围内。"),
    }
    english = {
        "cover":("What question does this paper try to answer?","Introduce the study population or input, the comparison and the evidence that will decide the question."),
        "problem_motivation":("What limitation motivates the study?","Distinguish the authors' objective from earlier findings. Attribute every cited baseline to its original comparison."),
        "method_overview":("How does the approach turn the question into a test?","Follow the inputs through the key operation to the output. Identify what the later experiment can measure."),
        "experimental_setup":("Which conditions make the results comparable?","Name the observation unit, comparator and evaluation conditions. Keep incompatible scales separate."),
        "key_results":("What does this comparison support?","Identify the comparator and units before reading the reported estimate. State the definition of any interval only when the source specifies it."),
        "ablation_analysis":("What changed between these conditions?","Identify the intervention and the controls. Limit the conclusion to the reported comparisons."),
        "limitations_discussion":("Where does the evidence stop?","Separate an observed failure from a setting the paper never tested. Describe the evidence needed to extend the claim."),
        "conclusion_takeaways":("What can we conclude about the opening question?","Tie the answer to the strongest reported comparison and state the boundary that matters for reuse."),
    }
    prompts = chinese if lang_is_zh else english
    question, guide = prompts.get(role,prompts["key_results"])
    if not hook:
        hook=(f"（约 {allocated_seconds} 秒）" if lang_is_zh else f"({allocated_seconds} s) ")+question
    if not walk:
        kind=(vis_obj or {}).get("evidence_kind")
        if has_visual and vis_label:
            if kind=="schematic_conceptual":
                guide=(f"{vis_label} 是示意图。按图中的连接顺序说明各部分的作用，图形大小不能用来估算效应。"
                       if lang_is_zh else f"Read {vis_label} as a schematic. Trace the connections without inferring effect sizes from shape areas.")
            elif kind=="mixed_comparison":
                guide=(f"先读 {vis_label} 中各行的比较对象和列单位。将引用的基线与本文实测值分开，再解释哪些条件允许直接比较。"
                       if lang_is_zh else f"Read the row labels and column units of {vis_label}. Distinguish cited baselines from current measurements and compare only like conditions.")
            else:
                guide=vis_label+" · "+guide
        walk=guide
    if not qa:
        markers=[]
        for evidence in ev_links:
            sec=str(evidence.get("section") or "")
            if sec in prompts or sec==role:
                sec=""
            suffix=str(evidence.get("figure_or_table_id") or "")
            label=("第 "+str(evidence["page"])+" 页" if lang_is_zh else "p."+str(evidence["page"])) if evidence.get("page") else ""
            if not label:
                continue
            label=" ".join(x for x in [label,sec,suffix] if x)
            if label not in markers:
                markers.append(label)
        qa=" · ".join(markers[:4]) if markers else ("页码待核对，暂不据此下结论。" if lang_is_zh else "No verified page locator. Withhold the claim.")
        if unc:
            qa+="\n"+unc
    if lang_is_zh:
        composed=f"【开场】{hook}\n【讲解】{walk}\n【原文核对】{qa}" if role=="cover" else f"【衔接】{hook}\n【讲解】{walk}\n【原文核对】{qa}"
    else:
        composed=f"[Opening] {hook}\n[Context] {walk}\n[Source] {qa}" if role=="cover" else f"[Transition] {hook}\n[Context] {walk}\n[Source] {qa}"

    # Retain every authored point shifted off the visible page. Compare to the
    # *actual* final lines after layout fitting, including case-specific edits.
    backup = _moved_to_notes(slide_spec, bullet_lines, lang_is_zh)
    if backup:
        composed += "\n" + backup
    return composed


def _moved_to_notes(spec: dict[str, Any], shown: list[str], zh: bool) -> str:
    visible = {" ".join(s.split()) for s in shown}
    saved = []
    for point in spec.get("bullets") or []:
        text = str(point.get("text", "") if isinstance(point, dict) else point).strip()
        clean = re.sub(r"^(?:[•▪▸*]\s+|•|▪|▸|-\s+)", "", text).strip()
        if clean and not any(" ".join(clean.split()) in line for line in visible) and clean not in saved:
            saved.append(clean)
    if not saved:
        return ""
    return ("【补充细节】" if zh else "[Supporting details] ") + "\n".join(saved)


def _caption_text(visual, zh):
    # Original caption and evidence links stay available for independent review.
    reviewed=visual.get("display_caption")
    if not isinstance(reviewed,str) or not reviewed.strip():
        return str(visual["caption"])
    label=str(visual["visual_id"])
    if zh:
        label=re.sub(r"^Fig(?:ure)?[.]?\s*(?=\d)","图 ",label,flags=re.I)
        label=re.sub(r"^Table\s*(?=\d)","表 ",label,flags=re.I)
    if visual.get("page"):
        label+=f'（第 {visual["page"]} 页）' if zh else f' (p.{visual["page"]})'
    return label+" "+reviewed.strip()


def _populate_caption_frame(tf,*args,**kwargs):
    from pptx.oxml.xmlchemy import OxmlElement
    _populate_text_frame(tf,*args,**kwargs)
    # Body placeholders may inherit a bullet and hanging indent from the master.
    for p in tf.paragraphs:
        props=p._p.get_or_add_pPr()
        for child in list(props):
            if child.tag.rsplit("}",1)[-1].startswith("bu"):
                props.remove(child)
        props.set("marL","0")
        props.set("indent","0")
        props.insert_element_before(OxmlElement("a:buNone"),"a:tabLst","a:defRPr","a:extLst")


def _caption_for_fit(badge: str, source_caption: str, limit: int = 135) -> str:
    # Keep the full statement for the actual layout fitter. If a complete first
    # sentence fits and no conditions are lost, use it. Never cut inside a unit.
    line = (badge + " " + source_caption).strip()
    if len(line) <= limit:
        return line
    parts = re.split(r"(?<=。)|(?<=[.!?])\s+(?=[A-Z])", line, maxsplit=1)
    if len(parts) == 2 and len(parts[0]) <= limit and not re.search(
            r"\d|[%±≤≥]|\b(?:under|when|if|only|except|but|however|limited)\b|仅|条件|局限|但", parts[1], re.I):
        return parts[0]
    return line


def generate_baseline_deck_spec(
    paper_bundle: dict[str, Any],
    constraints: dict[str, Any],
    template_profile: dict[str, Any] | None = None,
    starting_deck_profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a recovery/starter `deck_spec.json` reserving core problem, method, strongest result & scope slots."""
    raw_n = (
        constraints.get("exact_slide_count")
        or constraints.get("target_slide_count")
        or constraints.get("suggested_slide_count")
        or 10
    )
    target_n = max(1, int(raw_n))
    title = str(paper_bundle.get("primary_title") or "Academic Paper Presentation").strip()
    cjk_in_paper = len(re.findall(r"[\u4e00-\u9fff]", json.dumps(paper_bundle.get("sections", [])[:3], ensure_ascii=False)))
    req_lang = str(constraints.get("language") or "").lower()
    lang_is_zh = ("zh" in req_lang or "中" in req_lang) or (not req_lang and cjk_in_paper > 40)
    audience = str(constraints.get("audience") or ("同行学术汇报" if lang_is_zh else "Academic Peer Seminar"))
    duration = float(constraints.get("duration_minutes") or round(target_n * 1.0, 1))

    sections = paper_bundle.get("sections", [])
    figures = paper_bundle.get("figures", [])
    tables = paper_bundle.get("tables", [])
    docs = paper_bundle.get("documents") or [{}]
    src_doc = str(docs[0].get("source_path") or "")
    multi_doc = len(docs) > 1

    consumed_sentences: set[str] = set()

    def find_secs(*roles: str) -> list[dict[str, Any]]:
        # Caller order is intentional. Use Setup before Method, Results before Abstract.
        return [s for role in roles for s in sections if s.get("semantic_role") == role]

    def _shorten_sentence(s: str, max_zh: int = 54, max_en_words: int = 24) -> str:
        # The requested talk language need not match the original paper. Never
        # truncate a number, sign, interval, comparator, or pending qualification.
        s = re.sub(r"\s+", " ", s).strip()
        if len(re.findall(r"[\u3400-\u9fff]", s)) <= max_zh and len(s.split()) <= max_en_words:
            return s
        # Only complete, independent clauses may replace the entire sentence.
        # Keep the full text whenever the tail contains a quantitative condition.
        parts = re.split(r"(?<=[；;。！？])\s*", s, maxsplit=1)
        if len(parts) == 2 and len(parts[0]) >= 18 and not re.search(
            r"[\d±≤≥%]|\b(?:if|but|when|except|unless|only|under|however|although|while|assuming|limited|without|versus)\b|但|若|仅|条件|前提|局限|限制|例外", parts[1], re.I
        ):
            return parts[0].rstrip("；;")
        return s

    def _split_acad_sentences(text: str) -> list[str]:
        protected = re.sub(r"\b(Fig|Eq|Tab|Sec|al|vs|e\.g|i\.e)\.\s+", r"\1<DOT> ", text)
        parts = re.split(r"(?<=[.!?])\s+|(?<=[。！？])\s*", protected)
        return [p.replace("<DOT>", ".").strip() for p in parts if p.strip()]

    def concise_points_from_secs(sec_list: list[dict[str, Any]], limit: int = 3) -> tuple[list[str], list[dict[str, Any]]]:
        pts: list[str] = []
        links: list[dict[str, Any]] = []
        active_role=None
        for sc in sec_list:
            # Fallback sections are alternatives. Do not pad a short setup with a
            # displaced equation or pad a conclusion with a second introduction.
            if target_n>=5 and pts and sc.get("semantic_role")!=active_role:
                break
            paragraphs=sc.get("paragraphs", [])
            for pi,para in enumerate(paragraphs):
                for sent in _split_acad_sentences(para.get("text", "")):
                    s = sent.strip()
                    follow=None
                    if s.endswith((":","：")):
                        nxt=paragraphs[pi+1] if pi+1<len(paragraphs) else {}
                        tail=" ".join(str(nxt.get("text") or "").split())
                        if not re.search(r"[=≈≤≥∝]",tail) or not 3<=len(tail)<=220:
                            continue
                        follow=(nxt,tail)
                    if len(re.findall(r"[A-Za-z\u3400-\u9fff]",s))<6 and re.search(r"\d",s) and "=" not in s:
                        continue
                    if len(s) < (9 if re.search(r"[\u3400-\u9fff]", s) else 18) or s in consumed_sentences:
                        continue
                    short = _shorten_sentence(s)
                    if short and short not in pts:
                        consumed_sentences.add(s)
                        active_role=sc.get("semantic_role")
                        if follow:
                            short+=" "+follow[1]
                            consumed_sentences.add(follow[1])
                        pts.append(short)
                        links.append({
                            "source_file": sc.get("source_path", src_doc),
                            "section": sc.get("heading", ""),
                            "page": int(para.get("page", sc.get("start_page", 1))),
                            "bbox": para.get("bbox"),
                            "figure_or_table_id": None,
                            "doc_id": sc.get("doc_id"),
                            "verbatim_quote_or_numbers": s,
                        })
                        if follow:
                            continuation,raw_equation=follow
                            links.append({**links[-1],"bbox":continuation.get("bbox"),
                                "page":int(continuation.get("page") or links[-1]["page"]),
                                "verbatim_quote_or_numbers":raw_equation})
                    if len(pts) >= limit:
                        return pts, links
        fallback_txt = "详见原论文对应章节记录（未检出更多独立正文段落）" if lang_is_zh else "Refer to source paper section (no additional distinct prose)"
        return pts or [fallback_txt], links

    schem_figs = [f for f in figures if f.get("evidence_kind") == "schematic_conceptual"]
    emp_figs = [f for f in figures if f.get("evidence_kind") in ("experimental_data", "mixed_comparison")]
    emp_tables = [t for t in tables if t.get("evidence_kind") in ("experimental_data", "mixed_comparison")]
    emp_visuals: list[dict[str, Any]] = emp_figs + emp_tables

    non_sample_start_slides = [
        es for es in (starting_deck_profile or {}).get("existing_slides", [])
        if not es.get("is_sample_placeholder_slide")
    ]
    cover_src_no = non_sample_start_slides[0]["slide_number"] if non_sample_start_slides else None
    cover_defects = non_sample_start_slides[0].get("detected_defects", []) if non_sample_start_slides else []

    slides: list[dict[str, Any]] = [{
        "slide_number": 1,
        "source_slide_number": cover_src_no,
        "operation": ("keep" if not cover_defects else "edit_in_place") if cover_src_no else "add",
        "narrative_role": "cover",
        "layout_preference": "title_cover",
        "assertion_title": title,
        "subtitle": (
            f"{audience}   ·   {duration:g} 分钟"
            if lang_is_zh else
            f"{audience}   ·   {duration:g} min"
        ),
        "bullets": [],
        "visual": None,
        "evidence_links": [{
            "source_file": src_doc,
            "section": "Title & Front Matter",
            "page": 1,
            "bbox": None,
            "figure_or_table_id": None,
            "verbatim_quote_or_numbers": title,
        }],
        "adaptation_action": "adapted_cover_in_place" if cover_src_no else "created_from_paper",
        "uncertainty_notes": "",
    }]

    # Build priority-ordered narrative slots so short budgets (e.g. 4 slides) NEVER evict the primary result!
    def _make_primary_result_slot(v_idx: int, vis: dict[str, Any] | None) -> tuple[str, str, list[str], list[dict[str, Any]], dict[str, Any] | None]:
        if vis is None:
            has_res_sec = any(s.get("semantic_role") == "results_evidence" for s in sections)
            res_pts, res_links = concise_points_from_secs(find_secs("results_evidence", "abstract"), 3)
            hl = (
                "关键实验结果：原文报告的核心评估发现" if (lang_is_zh and has_res_sec)
                else ("原文核心结果摘要（未检出独立实验图表）" if lang_is_zh
                      else ("Key Reported Empirical Results" if has_res_sec else "Reported Findings Summary (No Standalone Empirical Visual)"))
            )
            return ("key_results", hl, res_pts, res_links, None)
        vid_disp = vis["scoped_id"] if multi_doc else vis["id"]
        v_mentions = vis.get("body_mentions") or [vis.get("caption_body", "")]
        v_pts = [_shorten_sentence(m, max_zh=56, max_en_words=24) for m in v_mentions[:3] if m]
        v_links: list[dict[str, Any]] = []
        for mention in v_mentions[:3]:
            norm_m = " ".join(str(mention).split())
            if not norm_m:
                continue
            for section in sections:
                if vis.get("doc_id") and section.get("doc_id") != vis["doc_id"]:
                    continue
                para = next((p for p in section.get("paragraphs", [])
                             if norm_m in " ".join(p.get("text", "").split())), None)
                if para is not None:
                    v_links.append({"doc_id": section.get("doc_id"), "source_file": section.get("source_path", src_doc),
                                    "section": section.get("heading"), "page": para.get("page"), "bbox": para.get("bbox"),
                                    "figure_or_table_id": vid_disp, "verbatim_quote_or_numbers": norm_m})
                    break
        if not v_pts:
            v_pts, v_links = concise_points_from_secs(find_secs("results_evidence"), 3)
        # Extract only named axes from the source. The title neither invents
        # a performance delta nor assumes which condition wins.
        source=" ".join(v_mentions[:2]+[str(vis.get("caption_body",""))])
        dims=[(zh,en) for pattern,zh,en in [
            (r"\baccuracy\b|准确率","准确率","accuracy"),(r"\blatency\b|延迟","延迟","latency"),
            (r"\brecall\b|召回率","召回率","recall"),(r"\bprecision\b|精确率","精确率","precision"),
            (r"\bthroughput\b|吞吐量","吞吐量","throughput"),(r"\bmemory\b|内存|显存","内存占用","memory"),
            (r"\brmse\b","RMSE","RMSE"),(r"\bMAE\b","MAE","MAE"),(r"\bAUC\b","AUC","AUC")]
            if re.search(pattern,source,re.I)]
        terms=("与" if lang_is_zh else " and ").join(d[0 if lang_is_zh else 1] for d in dims[:2])
        if re.search(r"\b(?:removing|ablation|without)\b|消融|移除",source,re.I):
            topic=("移除组件后，"+(dims[0][0] if dims else "结果")+"如何变化？" if lang_is_zh
                   else "What changes in the ablation?")
        elif terms:
            topic=(terms+"如何比较？" if lang_is_zh else "How do "+terms+" compare?" if len(dims)>1 else "Comparing "+terms)
        else:
            topic=("哪些比较有实验支持？" if lang_is_zh else "Which comparisons are supported?")
        hl=f"{vid_disp}   {topic}"
        return ("key_results", hl, v_pts, v_links, vis)

    m_vis = schem_figs[0] if schem_figs else None
    m_vis_disp = (m_vis["scoped_id"] if multi_doc else m_vis["id"]) if m_vis else ""
    m_vis_suffix = f" ({m_vis_disp})" if m_vis_disp else ""

    selected_bp: list[tuple[str, str, list[str], list[dict[str, Any]], dict[str, Any] | None]] = []
    if target_n == 2:
        selected_bp.append(_make_primary_result_slot(1, emp_visuals[0] if emp_visuals else None))
    elif target_n == 3:
        pm_pts, pm_links = concise_points_from_secs(find_secs("problem_motivation", "method_mechanism", "abstract"), 3)
        hl_pm = "研究问题与核心方法机制" if lang_is_zh else f"Problem Bottleneck & Proposed Method{m_vis_suffix}"
        selected_bp.append(("method_overview", hl_pm, pm_pts, pm_links, m_vis))
        selected_bp.append(_make_primary_result_slot(1, emp_visuals[0] if emp_visuals else None))
    elif target_n == 4:
        # 4-slide talk: Cover -> Problem & Method -> Primary Empirical Result -> Scope & Conclusions!
        pm_pts, pm_links = concise_points_from_secs(find_secs("problem_motivation", "method_mechanism"), 3)
        hl_pm = f"问题痛点与核心方法机制{m_vis_suffix}" if lang_is_zh else f"Problem Context & Core Mechanism{m_vis_suffix}"
        selected_bp.append(("method_overview", hl_pm, pm_pts, pm_links, m_vis))
        selected_bp.append(_make_primary_result_slot(1, emp_visuals[0] if emp_visuals else None))
        conc_pts, conc_links = concise_points_from_secs(find_secs("limitations_discussion", "conclusion", "abstract"), 3)
        hl_c = "适用边界与核心学术结论" if lang_is_zh else "Scope Boundaries & Key Scientific Takeaways"
        selected_bp.append(("conclusion_takeaways", hl_c, conc_pts, conc_links, None))
    elif target_n >= 5:
        prob_pts, prob_links = concise_points_from_secs(find_secs("problem_motivation", "abstract"), 3)
        selected_bp.append((
            "problem_motivation",
            ("研究从哪个问题出发？" if lang_is_zh else "What problem motivates this study?"),
            prob_pts, prob_links, None,
        ))
        meth_pts, meth_links = concise_points_from_secs(find_secs("method_mechanism"), 3)
        selected_bp.append((
            "method_overview",
            (f"方法如何运作？{m_vis_suffix}" if lang_is_zh else f"Proposed Method & Architecture{m_vis_suffix}"),
            meth_pts, meth_links, m_vis,
        ))
        if target_n >= 7:
            setup_pts, setup_links = concise_points_from_secs(find_secs("experimental_setup", "method_mechanism"), 3)
            selected_bp.append((
                "experimental_setup",
                ("哪些条件决定了结果能否比较？" if lang_is_zh else "Experimental Setup: Benchmarks, Metrics & Controlled Conditions"),
                setup_pts, setup_links, schem_figs[1] if len(schem_figs) > 1 else None,
            ))
        # Reserve closing slot(s) first, then fill empirical & ablation slots!
        closing_slots: list[tuple[str, str, list[str], list[dict[str, Any]], dict[str, Any] | None]] = []
        if target_n >= 6:
            lim_pts, lim_links = concise_points_from_secs(find_secs("limitations_discussion", "discussion"), 3)
            closing_slots.append((
                "limitations_discussion",
                ("结论的适用范围到哪里为止？" if lang_is_zh else "Limitations, Assumptions & Scope Boundaries"),
                lim_pts, lim_links, None,
            ))
        conc_pts, conc_links = concise_points_from_secs(find_secs("conclusion", "abstract"), 3)
        closing_slots.append((
            "conclusion_takeaways",
            ("这些证据回答了什么问题？" if lang_is_zh else "Conclusions & Key Scientific Takeaways"),
            conc_pts, conc_links, None,
        ))

        rem_result_budget = max(1, (target_n - 1) - len(selected_bp) - len(closing_slots))
        if not emp_visuals:
            selected_bp.append(_make_primary_result_slot(1, None))
        else:
            for v_i, vis in enumerate(emp_visuals[:rem_result_budget], 1):
                selected_bp.append(_make_primary_result_slot(v_i, vis))

        next_vis_idx = rem_result_budget
        while len(selected_bp) + len(closing_slots) < (target_n - 1):
            extra_no = len(selected_bp) + 1
            ab_pts, ab_links = concise_points_from_secs(find_secs("ablation_analysis", "discussion", "results_evidence"), 3)
            extra_vis = emp_visuals[next_vis_idx] if next_vis_idx < len(emp_visuals) else None
            next_vis_idx += 1
            selected_bp.append((
                "ablation_analysis",
                (f"消融对比与深入机理验证（证据 {extra_no}）" if lang_is_zh else f"Ablation & Comparative Analysis ({extra_no})"),
                ab_pts, ab_links, extra_vis,
            ))
        selected_bp.extend(closing_slots)
        selected_bp = selected_bp[: target_n - 1]

    # Semantic matching of remaining starting-deck slides by title/visual overlap rather than blind index position
    rem_start_slides = list(non_sample_start_slides[1:])

    def _pop_best_starting_slide(role_name: str, headline_txt: str) -> dict[str, Any] | None:
        if not rem_start_slides:
            return None
        best_i = 0
        best_sc = -1.0
        for idx_s, cand_s in enumerate(rem_start_slides):
            sc = compute_text_jaccard(headline_txt, cand_s.get("title", "") + " " + " ".join(cand_s.get("bullets", [])[:2]))
            if role_name in ("key_results", "ablation_analysis") and (cand_s.get("chart_count") or cand_s.get("table_count") or cand_s.get("image_count")):
                sc += 0.25
            if sc > best_sc:
                best_sc = sc
                best_i = idx_s
        return rem_start_slides.pop(best_i)

    for idx_offset, (role, h_title, pts, carried_links, vis_obj) in enumerate(selected_bp, 2):
        vis_spec = None
        ev_list: list[dict[str, Any]] = list(carried_links)
        if vis_obj is not None:
            is_tbl = vis_obj.get("visual_type") == "table"
            struct_rows = vis_obj.get("structured_rows")
            use_native_tbl = bool(is_tbl and struct_rows and len(struct_rows) <= 9 and max(len(r) for r in struct_rows) <= 7)
            vid_out = vis_obj["scoped_id"] if multi_doc else vis_obj["id"]
            vis_spec = {
                "visual_id": vid_out,
                "doc_id": vis_obj.get("doc_id"),
                "visual_type": "native_table" if use_native_tbl else "figure_image",
                "image_path": vis_obj.get("crop_path", ""),
                "table_rows": struct_rows if use_native_tbl else None,
                "evidence_kind": vis_obj.get("evidence_kind", "unverified"),
                "caption": f"{vis_obj['id']} (p.{vis_obj.get('page', '?')}): {vis_obj.get('caption_body', '')}",
                "page": int(vis_obj.get("page", 1)),
                "bbox": vis_obj.get("crop_bbox"),
            }
            ev_list.insert(0, {
                "source_file": vis_obj.get("source_path", src_doc),
                "doc_id": vis_obj.get("doc_id"),
                "section": role,
                "page": int(vis_obj.get("page", 1)),
                "bbox": vis_obj.get("crop_bbox"),
                "figure_or_table_id": vid_out,
                "verbatim_quote_or_numbers": vis_obj.get("caption", ""),
            })
        if not ev_list:
            # A missing paragraph has no page number. The existing review gate
            # will ask for a real locator before a final deck can be accepted.
            h_title = "待核实的原文依据" if lang_is_zh else "Source evidence to verify"
            pts = ["尚未找到可核实的原文段落。"] if lang_is_zh else ["No passage verified yet."]
        matched_src = _pop_best_starting_slide(role, h_title)
        src_no_b = matched_src["slide_number"] if matched_src else None
        op_b = (
            ("keep" if not matched_src.get("detected_defects") else "edit_in_place")
            if matched_src else "add"
        )
        slides.append({
            "slide_number": idx_offset,
            "source_slide_number": src_no_b,
            "operation": op_b,
            "narrative_role": role,
            "assertion_title": h_title,
            "bullets": ([] if op_b == "keep" else pts),
            "visual": (None if op_b == "keep" else vis_spec),
            "evidence_links": ev_list,
            "adaptation_action": f"{op_b}_from_starting_slide_{src_no_b}" if src_no_b else "created_from_paper",
            "uncertainty_notes": "",
        })

    alloc_secs = _allocate_exact_integer_seconds(slides, max(target_n, int(round(duration * 60.0))))
    for i, sl in enumerate(slides):
        sl["allocated_seconds"] = alloc_secs[i]

    return {
        "deck_title": title,
        "language": "zh" if lang_is_zh else "en",
        "audience": audience,
        "duration_minutes": duration,
        "target_slide_count": target_n,
        "footer_text": title[:42],
        "slides": slides,
    }


def _mint_unique_part_uri(base_partname: str, dst_pkg: Any, counter: list[int]) -> PackURI:
    existing = {str(p.partname) for p in dst_pkg.iter_parts()}
    stem, dot, ext = base_partname.rpartition(".")
    while True:
        counter[0] += 1
        cand = f"{stem}_m{counter[0]}.{ext}" if dot else f"{base_partname}_m{counter[0]}"
        if cand not in existing:
            return PackURI(cand)


def _is_slide_or_master_part(part: Any) -> bool:
    ct = str(getattr(part, "content_type", "")).lower()
    pn = str(getattr(part, "partname", "")).lower()
    return (
        "presentationml.slide+xml" in ct
        or "presentationml.slidelayout+xml" in ct
        or "presentationml.slidemaster+xml" in ct
        or "presentationml.notesslide+xml" in ct
        or pn.startswith(("/ppt/slides/slide", "/ppt/slidelayouts/", "/ppt/slidemasters/", "/ppt/notesslides/"))
    )


def _rewrite_all_rel_attrs_on_element(
    root_el: Any,
    rid_map: dict[str, str],
    dead_rids: set[str] | None = None,
) -> None:
    """Rewrite EVERY attribute in the OpenXML relationships namespace (`r:*`), cleaning dead hyperlinks."""
    dead_rids = dead_rids or set()
    rel_prefix = f"{{{REL_NS}}}"
    for node in list(root_el.iter()):
        for attr_name, old_val in list(node.attrib.items()):
            if attr_name.startswith(rel_prefix):
                if old_val in dead_rids:
                    # Remove dead internal slide-jump hyperlink cleanly rather than leaving a dangling rId
                    if node.tag.endswith(("hlinkClick", "hlinkHover")):
                        parent = node.getparent()
                        if parent is not None:
                            parent.remove(node)
                            break
                    else:
                        del node.attrib[attr_name]
                elif old_val in rid_map:
                    node.set(attr_name, rid_map[old_val])


def _clone_opc_part_graph(
    src_part: Any,
    dst_pkg: Any,
    memo: dict[Any, Any],
    counter: list[int],
    slide_part_map: dict[str, Any] | None = None,
    warnings_out: list[str] | None = None,
) -> Any:
    """Recursively clone an OPC part graph checking partname occupancy and remapping all `r:*` attributes."""
    src_uri = str(src_part.partname)
    if slide_part_map and src_uri in slide_part_map:
        return slide_part_map[src_uri]
    if src_uri in memo:
        return memo[src_uri]

    new_uri = _mint_unique_part_uri(src_uri, dst_pkg, counter)
    blob = src_part.blob
    new_part = Part(new_uri, src_part.content_type, dst_pkg, blob)
    memo[src_uri] = new_part

    rid_map: dict[str, str] = {}
    dead_rids: set[str] = set()
    for old_rid, rel in src_part.rels.items():
        if rel.is_external:
            rid_map[old_rid] = new_part.relate_to(rel.target_ref, rel.reltype, is_external=True)
        else:
            tgt_part = rel.target_part
            tgt_uri = str(tgt_part.partname)
            if slide_part_map and tgt_uri in slide_part_map:
                rid_map[old_rid] = new_part.relate_to(slide_part_map[tgt_uri], rel.reltype)
            elif _is_slide_or_master_part(tgt_part):
                dead_rids.add(old_rid)
                if warnings_out is not None:
                    warnings_out.append(f"Stripped internal link from '{src_uri}' to unretained part '{tgt_uri}'.")
            else:
                child_new = _clone_opc_part_graph(
                    tgt_part, dst_pkg, memo, counter,
                    slide_part_map=slide_part_map, warnings_out=warnings_out,
                )
                rid_map[old_rid] = new_part.relate_to(child_new, rel.reltype)

    is_xml = ("xml" in str(src_part.content_type).lower()) or src_uri.lower().endswith(".xml")
    if is_xml and (rid_map or dead_rids):
        root = etree.fromstring(blob)
        _rewrite_all_rel_attrs_on_element(root, rid_map, dead_rids=dead_rids)
        new_part._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    return new_part


def _find_direct_shape_xfrm(el: Any) -> Any | None:
    """Locate ONLY the shape's direct `<a:xfrm>` or `<p:xfrm>` (never descending into group children!)."""
    sp_pr = el.find(qn("p:spPr"))
    if sp_pr is not None:
        xf = sp_pr.find(qn("a:xfrm"))
        if xf is not None:
            return xf
    grp_pr = el.find(qn("p:grpSpPr"))
    if grp_pr is not None:
        xf = grp_pr.find(qn("a:xfrm"))
        if xf is not None:
            return xf
    p_xf = el.find(qn("p:xfrm"))
    if p_xf is not None:
        return p_xf
    return None


def _scale_xml_xfrm(el: Any, sx: float, sy: float) -> None:
    """Scale direct shape transform: aspect-locked for images & groups; grid-aware for tables!"""
    if abs(sx - 1.0) <= 0.005 and abs(sy - 1.0) <= 0.005:
        return

    tag_local = etree.QName(el.tag).localname if isinstance(el.tag, str) else ""
    has_blip = (el.find(f".//{{{DML_NS}}}blip") is not None)
    is_pic_or_group = tag_local in ("pic", "grpSp") or has_blip
    tbl_el = el.find(f".//{{{DML_NS}}}tbl") if tag_local == "graphicFrame" else None

    xfrm = _find_direct_shape_xfrm(el)
    if xfrm is None:
        return
    off = xfrm.find(qn("a:off"))
    ext = xfrm.find(qn("a:ext"))
    if off is None or ext is None:
        return

    try:
        ox = int(off.get("x", "0"))
        oy = int(off.get("y", "0"))
        ocx = int(ext.get("cx", "0"))
        ocy = int(ext.get("cy", "0"))
    except ValueError:
        return

    if tbl_el is not None:
        # Scale real table `<a:gridCol>` widths and `<a:tr>` row heights and derive frame extents directly!
        col_sum = 0
        tbl_grid = tbl_el.find(f"{{{DML_NS}}}tblGrid")
        if tbl_grid is not None:
            for gc in tbl_grid.findall(f"{{{DML_NS}}}gridCol"):
                if gc.get("w") is not None:
                    nw = max(1, int(round(int(gc.get("w")) * sx)))
                    gc.set("w", str(nw))
                    col_sum += nw
        row_sum = 0
        for tr in tbl_el.findall(f"{{{DML_NS}}}tr"):
            if tr.get("h") is not None:
                nh = max(1, int(round(int(tr.get("h")) * sy)))
                tr.set("h", str(nh))
                row_sum += nh
        off.set("x", str(int(round(ox * sx))))
        off.set("y", str(int(round(oy * sy))))
        ext.set("cx", str(col_sum if col_sum > 0 else int(round(ocx * sx))))
        ext.set("cy", str(row_sum if row_sum > 0 else int(round(ocy * sy))))
        return

    if is_pic_or_group:
        # Uniform scale `min(sx, sy)` centered inside target proportional slot -> 0% aspect-ratio distortion!
        s_uni = min(sx, sy)
        box_x = ox * sx
        box_y = oy * sy
        box_w = ocx * sx
        box_h = ocy * sy
        new_w = int(round(ocx * s_uni))
        new_h = int(round(ocy * s_uni))
        new_x = int(round(box_x + (box_w - new_w) * 0.5))
        new_y = int(round(box_y + (box_h - new_h) * 0.5))
        off.set("x", str(new_x))
        off.set("y", str(new_y))
        ext.set("cx", str(max(1, new_w)))
        ext.set("cy", str(max(1, new_h)))
    else:
        off.set("x", str(int(round(ox * sx))))
        off.set("y", str(int(round(oy * sy))))
        ext.set("cx", str(max(1, int(round(ocx * sx)))))
        ext.set("cy", str(max(1, int(round(ocy * sy)))))


def _assign_unique_shape_ids_on_cloned_xml(
    el: Any,
    used_ids: set[int],
    source_to_dest_map: dict[int, int],
    strip_ph_tag: bool = True,
) -> int:
    """Assign collision-free `<p:cNvPr id="...">` IDs across `el` and all nested `<p:grpSp>` children."""
    top_new_id = 0
    next_cand = max(used_ids, default=1) + 1
    for node in el.iter():
        if isinstance(node.tag, str) and node.tag.endswith("cNvPr") and node.get("id") is not None:
            try:
                old_id = int(node.get("id"))
            except ValueError:
                old_id = -1
            while next_cand in used_ids:
                next_cand += 1
            new_id = next_cand
            used_ids.add(new_id)
            next_cand += 1
            node.set("id", str(new_id))
            if old_id > 0:
                source_to_dest_map[old_id] = new_id
            if top_new_id == 0:
                top_new_id = new_id
        elif strip_ph_tag and isinstance(node.tag, str) and node.tag == qn("p:ph"):
            # Cloned floating/rich shapes must not masquerade as target layout placeholders with colliding idx!
            parent = node.getparent()
            if parent is not None:
                parent.remove(node)
    return top_new_id


def _migrate_starting_slide_onto_template_slide(
    src_slide: Any,
    dst_slide: Any,
    dst_prs: Presentation,
    sx: float,
    sy: float,
    opc_memo: dict[Any, Any],
    opc_counter: list[int],
    slide_part_map: dict[str, Any],
    ea_font: str,
    preserve_notes: bool = True,
) -> dict[str, Any]:
    """Migrate starting-deck slide content, rich objects, backgrounds, links & notes with full ID mapping."""
    copied_counts = {"charts": 0, "groups": 0, "tables": 0, "pictures": 0, "other_shapes": 0}
    source_to_dest_map: dict[int, int] = {}
    source_ph_to_dest_map: dict[int, int] = {}
    migration_warnings: list[str] = []

    used_ids: set[int] = {
        int(node.get("id"))
        for node in dst_slide._element.iter()
        if isinstance(node.tag, str) and node.tag.endswith("cNvPr") and str(node.get("id") or "").isdigit()
    }

    # Check unsupported slide-level timing/transition XML and report transparently
    for tag_name, label in (("p:transition", "slide_transition"), ("p:timing", "slide_animations_timing")):
        if src_slide._element.find(qn(tag_name)) is not None:
            migration_warnings.append(f"Source slide contained {label} which is omitted on target master migration.")

    # Migrate custom slide-level background `<p:bg>` if present on source slide
    src_bg = src_slide._element.find(f"{{{PML_NS}}}cSld/{{{PML_NS}}}bg")
    dst_csld = dst_slide._element.find(f"{{{PML_NS}}}cSld")
    if src_bg is not None and dst_csld is not None and dst_csld.find(f"{{{PML_NS}}}bg") is None:
        bg_copy = copy.deepcopy(src_bg)
        bg_rid_map: dict[str, str] = {}
        for node in bg_copy.iter():
            for attr_n, old_r in list(node.attrib.items()):
                if attr_n.startswith(f"{{{REL_NS}}}") and old_r in src_slide.part.rels:
                    rel = src_slide.part.rels[old_r]
                    if not rel.is_external and "image" in rel.reltype:
                        _, nr = dst_slide.part.get_or_add_image_part(io.BytesIO(rel.target_part.blob))
                        bg_rid_map[old_r] = nr
        _rewrite_all_rel_attrs_on_element(bg_copy, bg_rid_map)
        dst_csld.insert(0, bg_copy)

    # 1. Migrate title preserving run styling and record old->new shape/placeholder ID map
    src_title, src_title_txt = _resolve_best_slide_title(src_slide)
    dst_title = dst_slide.shapes.title
    if dst_title is None:
        for ph in dst_slide.placeholders:
            if ph.placeholder_format.type in TITLE_PH_TYPES:
                dst_title = ph
                break

    if src_title is not None and getattr(src_title, "has_text_frame", False) and src_title_txt:
        src_tid = int(getattr(src_title, "shape_id", 0))
        if dst_title is not None and dst_title.has_text_frame:
            _copy_paragraphs_with_runs(src_title.text_frame, dst_title.text_frame, default_ea_font=ea_font)
            dst_tid = int(getattr(dst_title, "shape_id", 0))
            if src_tid > 0 and dst_tid > 0:
                source_to_dest_map[src_tid] = dst_tid
            if getattr(src_title, "is_placeholder", False):
                source_ph_to_dest_map[int(src_title.placeholder_format.idx)] = dst_tid
        else:
            tb = dst_slide.shapes.add_textbox(int(dst_prs.slide_width * 0.06), int(dst_prs.slide_height * 0.05), int(dst_prs.slide_width * 0.88), int(dst_prs.slide_height * 0.12))
            _copy_paragraphs_with_runs(src_title.text_frame, tb.text_frame, default_ea_font=ea_font)
            dst_tid = int(getattr(tb, "shape_id", 0))
            used_ids.add(dst_tid)
            if src_tid > 0:
                source_to_dest_map[src_tid] = dst_tid

    # 2. Separate source text placeholders (preserving distinct regions!) from rich/custom shapes
    src_text_placeholders: list[Any] = []
    cloned_rich_objects = False

    for shp in src_slide.shapes:
        if src_title is not None and shp == src_title:
            continue
        is_ph = getattr(shp, "is_placeholder", False)
        if is_ph and shp.placeholder_format.type in META_PH_TYPES:
            continue

        is_rich_native = (
            getattr(shp, "has_chart", False)
            or getattr(shp, "has_table", False)
            or shp.shape_type == MSO_SHAPE_TYPE.GROUP
            or shp.shape_type == MSO_SHAPE_TYPE.PICTURE
            or hasattr(shp, "image")
        )
        if is_ph and getattr(shp, "has_text_frame", False) and not is_rich_native:
            if shp.text_frame.text.strip():
                src_text_placeholders.append(shp)
            continue

        el = copy.deepcopy(shp._element)
        _scale_xml_xfrm(el, sx, sy)
        _assign_unique_shape_ids_on_cloned_xml(el, used_ids, source_to_dest_map, strip_ph_tag=True)

        rid_map: dict[str, str] = {}
        dead_rids: set[str] = set()
        for node in el.iter():
            for attr_name, old_rid in list(node.attrib.items()):
                if attr_name.startswith(f"{{{REL_NS}}}") and old_rid and old_rid in src_slide.part.rels:
                    if old_rid in rid_map or old_rid in dead_rids:
                        continue
                    rel = src_slide.part.rels[old_rid]
                    if rel.is_external:
                        rid_map[old_rid] = dst_slide.part.relate_to(rel.target_ref, rel.reltype, is_external=True)
                    elif "image" in rel.reltype:
                        _, new_rid = dst_slide.part.get_or_add_image_part(io.BytesIO(rel.target_part.blob))
                        rid_map[old_rid] = new_rid
                    else:
                        tgt_part = rel.target_part
                        tgt_uri = str(tgt_part.partname)
                        if tgt_uri in slide_part_map:
                            rid_map[old_rid] = dst_slide.part.relate_to(slide_part_map[tgt_uri], rel.reltype)
                        elif _is_slide_or_master_part(tgt_part):
                            dead_rids.add(old_rid)
                            migration_warnings.append(f"Stripped hyperlink to unretained slide '{tgt_uri}'.")
                        else:
                            cloned_part = _clone_opc_part_graph(
                                tgt_part, dst_prs.part.package, opc_memo, opc_counter,
                                slide_part_map=slide_part_map, warnings_out=migration_warnings,
                            )
                            rid_map[old_rid] = dst_slide.part.relate_to(cloned_part, rel.reltype)

        _rewrite_all_rel_attrs_on_element(el, rid_map, dead_rids=dead_rids)
        dst_slide.shapes._spTree.insert_element_before(el, "p:extLst")
        cloned_rich_objects = True

        if getattr(shp, "has_chart", False):
            copied_counts["charts"] += 1
        elif shp.shape_type == MSO_SHAPE_TYPE.GROUP:
            copied_counts["groups"] += 1
        elif getattr(shp, "has_table", False):
            copied_counts["tables"] += 1
        elif shp.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(shp, "image"):
            copied_counts["pictures"] += 1
        else:
            copied_counts["other_shapes"] += 1

    # 3. Bind each source text placeholder one-to-one onto destination placeholders (or scaled fallback boxes — NEVER dropping text!)
    src_text_placeholders.sort(key=lambda s: (int(s.left or 0), int(s.top or 0)))
    dst_body_phs = [
        ph for ph in dst_slide.placeholders
        if ph != dst_title and ph.placeholder_format.type in (CONTENT_PH_TYPES | SUBTITLE_PH_TYPES) and ph.has_text_frame
    ]
    dst_body_phs.sort(key=lambda s: (int(s.left or 0), int(s.top or 0)))

    used_dst_phs: set[int] = set()
    src_sw = int(round(dst_prs.slide_width / max(1e-6, sx)))
    src_sh = int(round(dst_prs.slide_height / max(1e-6, sy)))
    for i, src_ph in enumerate(src_text_placeholders):
        src_sid = int(getattr(src_ph, "shape_id", 0))
        src_pidx = int(src_ph.placeholder_format.idx)
        bx, by, bw, bh = resolve_shape_bbox(src_ph, src_slide.slide_layout, src_sw, src_sh)
        if i < len(dst_body_phs):
            d_ph = dst_body_phs[i]
            used_dst_phs.add(id(d_ph))
            if cloned_rich_objects:
                # Preserve source placeholder proportional region so destination placeholder never expands over migrated visuals!
                d_ph.left = int(round(bx * sx))
                d_ph.top = int(round(by * sy))
                d_ph.width = max(int(Inches(1.5)), int(round(bw * sx)))
                d_ph.height = max(int(Inches(0.7)), int(round(bh * sy)))
            _copy_paragraphs_with_runs(src_ph.text_frame, d_ph.text_frame, default_ea_font=ea_font)
            d_sid = int(getattr(d_ph, "shape_id", 0))
        else:
            # Destination layout had fewer body placeholders than source: create scaled editable frame so zero text is dropped!
            fb = dst_slide.shapes.add_textbox(
                int(round(bx * sx)),
                int(round(by * sy)),
                max(int(Inches(1.5)), int(round(bw * sx))),
                max(int(Inches(0.8)), int(round(bh * sy))),
            )
            _copy_paragraphs_with_runs(src_ph.text_frame, fb.text_frame, default_ea_font=ea_font)
            d_sid = int(getattr(fb, "shape_id", 0))
            used_ids.add(d_sid)
        if src_sid > 0 and d_sid > 0:
            source_to_dest_map[src_sid] = d_sid
        if d_sid > 0:
            source_ph_to_dest_map[src_pidx] = d_sid

    # Remove unused empty destination body/picture placeholders so ghost prompt frames don't overlap migrated visuals
    for d_ph in list(dst_slide.placeholders):
        if d_ph == dst_title or d_ph.placeholder_format.type in META_PH_TYPES:
            continue
        if id(d_ph) not in used_dst_phs:
            has_txt = getattr(d_ph, "has_text_frame", False) and bool(d_ph.text_frame.text.strip())
            if not has_txt and (cloned_rich_objects or src_text_placeholders):
                try:
                    d_ph._element.getparent().remove(d_ph._element)
                except Exception:
                    pass

    if preserve_notes and src_slide.has_notes_slide and src_slide.notes_slide.notes_text_frame:
        src_ntf = src_slide.notes_slide.notes_text_frame
        if src_ntf.text.strip() and dst_slide.notes_slide.notes_text_frame is not None:
            _copy_paragraphs_with_runs(src_ntf, dst_slide.notes_slide.notes_text_frame, default_ea_font=ea_font)

    return {
        "copied_counts": copied_counts,
        "source_shape_to_dest_map": source_to_dest_map,
        "source_ph_to_dest_map": source_ph_to_dest_map,
        "warnings": migration_warnings,
    }


def _find_shape_by_id_recursive(shapes: Any, target_id: int) -> Any | None:
    for shp in shapes:
        if int(getattr(shp, "shape_id", -1)) == target_id:
            return shp
        if shp.shape_type == MSO_SHAPE_TYPE.GROUP and hasattr(shp, "shapes"):
            found = _find_shape_by_id_recursive(shp.shapes, target_id)
            if found is not None:
                return found
    return None


def _apply_targeted_in_place_edits(
    slide: Any,
    s_spec: dict[str, Any],
    sw: int,
    sh: int,
    ea_font: str,
    latin_font: str | None,
    accent_rgb: RGBColor,
    muted_rgb: RGBColor,
    resolved_vis: dict[str, Any] | None,
    lang_is_zh: bool,
    change_records: list[dict[str, Any]],
    slide_idx: int,
    shape_id_map: dict[int, int] | None = None,
    ph_id_map: dict[int, int] | None = None,
    allocated_seconds: int = 60,
) -> None:
    """Patch only explicitly targeted fields on an existing/migrated slide, honoring `shape_id_map`."""
    layout = slide.slide_layout
    shape_id_map = shape_id_map or {}
    ph_id_map = ph_id_map or {}

    # 1. Title patch
    if "assertion_title" in s_spec or "title" in s_spec:
        new_title = str(s_spec.get("assertion_title") or s_spec.get("title") or "").strip()
        if new_title:
            t_shp, _ = _resolve_best_slide_title(slide)
            if t_shp is not None and getattr(t_shp, "has_text_frame", False):
                tx, ty, tw, th = resolve_shape_bbox(t_shp, layout, sw, sh)
                t_pt, req_th, fits_t = choose_fitted_font_pt([(new_title, 0)], tw, th, 24.0, 20.0, 1.15, 2.0)
                if not fits_t and req_th > th:
                    t_shp.left, t_shp.top, t_shp.width, t_shp.height = tx, ty, tw, min(int(sh * 0.24), req_th + int(Pt(4)))
                _populate_text_frame(
                    t_shp.text_frame, [(new_title, 0)], font_pt=t_pt,
                    ea_font=ea_font, latin_font=latin_font, bold_first=True, space_after_pt=2.0, min_pt_floor=19.5,
                )

    # 2. Subtitle patch
    if "subtitle" in s_spec and s_spec.get("subtitle") is not None:
        sub_str = str(s_spec["subtitle"]).strip()
        for ph in slide.placeholders:
            if ph.placeholder_format.type == PP_PLACEHOLDER.SUBTITLE and ph.has_text_frame:
                _populate_text_frame(
                    ph.text_frame, [(sub_str, 0)], font_pt=16.0,
                    ea_font=ea_font, latin_font=latin_font, space_after_pt=3.0, min_pt_floor=12.0,
                )
                break

    # 3. Body / Bullets patch (`bullets: []` does NOT clear text unless `clear_bullets: true` is explicitly set!)
    explicit_clear = (s_spec.get("clear_bullets") is True)
    has_new_bullets = isinstance(s_spec.get("bullets"), list) and len(s_spec["bullets"]) > 0

    req_shape_id = s_spec.get("target_shape_id")
    req_ph_idx = s_spec.get("target_placeholder_idx")

    if explicit_clear or has_new_bullets or req_shape_id is not None or req_ph_idx is not None:
        target_shp = None
        if _is_strict_int(req_shape_id):
            eff_sid = shape_id_map.get(int(req_shape_id), int(req_shape_id))
            target_shp = _find_shape_by_id_recursive(slide.shapes, eff_sid)
            if target_shp is None or not getattr(target_shp, "has_text_frame", False):
                raise ValueError(
                    f"Slide {slide_idx}: explicit target_shape_id={req_shape_id} (mapped={eff_sid}) not found or lacks text_frame."
                )
        elif _is_strict_int(req_ph_idx):
            if int(req_ph_idx) in ph_id_map:
                target_shp = _find_shape_by_id_recursive(slide.shapes, ph_id_map[int(req_ph_idx)])
            if target_shp is None:
                target_shp = _get_slide_placeholder_by_idx(slide, int(req_ph_idx))
            if target_shp is None or not getattr(target_shp, "has_text_frame", False):
                raise ValueError(
                    f"Slide {slide_idx}: explicit target_placeholder_idx={req_ph_idx} not found or lacks text_frame."
                )

        if target_shp is None and (explicit_clear or has_new_bullets):
            t_ref, _ = _resolve_best_slide_title(slide)
            ph_cands: list[tuple[int, Any]] = []
            tb_cands: list[tuple[int, Any]] = []
            for shp in slide.shapes:
                if t_ref is not None and shp == t_ref:
                    continue
                if not getattr(shp, "has_text_frame", False):
                    continue
                if getattr(shp, "is_placeholder", False):
                    if shp.placeholder_format.type in META_PH_TYPES:
                        continue
                    _, _, bw, bh = resolve_shape_bbox(shp, layout, sw, sh)
                    ph_cands.append((bw * bh, shp))
                else:
                    _, _, bw, bh = resolve_shape_bbox(shp, layout, sw, sh)
                    tb_cands.append((bw * bh, shp))
            if ph_cands:
                ph_cands.sort(key=lambda t: t[0], reverse=True)
                target_shp = ph_cands[0][1]
            elif tb_cands:
                tb_cands.sort(key=lambda t: t[0], reverse=True)
                target_shp = tb_cands[0][1]

        if explicit_clear and not has_new_bullets:
            if target_shp is not None:
                target_shp.text_frame.clear()
        elif has_new_bullets:
            bullets_norm, trim_logs = _normalize_bullets(list(s_spec["bullets"]), lang_is_zh=lang_is_zh)
            for tl in trim_logs:
                change_records.append({"stage": "density_guard", "slide_number": slide_idx, "detail": tl})
            if target_shp is None:
                target_shp = slide.shapes.add_textbox(
                    int(sw * 0.06), int(sh * 0.22),
                    int(sw * 0.44 if resolved_vis else sw * 0.88), int(sh * 0.64),
                )
            _, _, bw, bh = resolve_shape_bbox(target_shp, layout, sw, sh)
            is_group_child = target_shp not in list(slide.shapes)
            if resolved_vis is not None and not is_group_child and bw > int(sw * 0.65):
                ox, oy, ow, oh = resolve_shape_bbox(target_shp, layout, sw, sh)
                bw = int(ow * 0.46)
                target_shp.left, target_shp.top, target_shp.width, target_shp.height = ox, oy, bw, oh
            floor_pt = 10.5 if is_group_child else 14.0
            pref_pt = 12.5 if is_group_child else 17.5
            b_pt, _, fits = choose_fitted_font_pt(bullets_norm, bw, bh, pref_pt, floor_pt, 1.22, 4.0)
            if not fits:
                change_records.append({
                    "stage": "fit_warning",
                    "slide_number": slide_idx,
                    "detail": f"In-place text required floor {floor_pt}pt fit; tighten bullet phrasing if overflow audit triggers.",
                })
            _populate_text_frame(
                target_shp.text_frame, bullets_norm, font_pt=b_pt,
                ea_font=ea_font, latin_font=latin_font, space_after_pt=4.0, min_pt_floor=floor_pt,
            )

    # 4. Optional visual addition or explicit targeted replacement (ZERO backslash inside f-string!)
    if resolved_vis is not None:
        vis_raw = s_spec.get("visual") if isinstance(s_spec.get("visual"), dict) else {}
        rep_sid_raw = (
            vis_raw.get("replace_target_shape_id")
            if vis_raw.get("replace_target_shape_id") is not None
            else (vis_raw.get("target_shape_id") if vis_raw.get("target_shape_id") is not None else s_spec.get("replace_target_shape_id"))
        )
        v_act = str(
            vis_raw.get("visual_action")
            or vis_raw.get("action")
            or s_spec.get("visual_action")
            or ("replace" if rep_sid_raw is not None else "add")
        ).lower()

        vx = int(sw * 0.52)
        vy = int(sh * 0.22)
        vw = int(sw * 0.42)
        vh = int(sh * 0.64)

        if v_act == "replace":
            if not _is_strict_int(rep_sid_raw):
                raise ValueError(f"Slide {slide_idx}: visual replacement requires integer replace_target_shape_id.")
            eff_rep_id = shape_id_map.get(int(rep_sid_raw), int(rep_sid_raw))
            old_vis_shp = _find_shape_by_id_recursive(slide.shapes, eff_rep_id)
            if old_vis_shp is None:
                raise ValueError(f"Slide {slide_idx}: replace_target_shape_id={rep_sid_raw} (mapped={eff_rep_id}) not found.")
            vx, vy, vw, vh = resolve_shape_bbox(old_vis_shp, layout, sw, sh)
            parent_el = old_vis_shp._element.getparent()
            if parent_el is not None:
                parent_el.remove(old_vis_shp._element)

        badge = _format_evidence_badge(resolved_vis["evidence_kind"], lang_is_zh)
        clean_caption = re.sub(r"\s+", " ", _caption_text(resolved_vis,lang_is_zh)).strip()
        cap_line = _caption_for_fit(badge, clean_caption)
        cap_pt, req_cap_h, _ = choose_fitted_font_pt(
            [(cap_line, 0)], vw, max(int(Pt(48)), int(vh * 0.38)),
            preferred_pt=11.0, floor_pt=10.0, line_spacing=1.18, space_after_pt=1.0,
        )
        cap_h = min(int(vh * 0.44), max(int(Pt(38)), req_cap_h + int(Pt(8))))
        img_h = max(int(Pt(48)), vh - cap_h - int(Pt(6)))

        if resolved_vis["mode"] == "image":
            _place_aspect_locked_image(slide, resolved_vis["image_path"], vx, vy, vw, img_h)
        else:
            _place_native_editable_table(slide, resolved_vis["rows"], vx, vy, vw, img_h, accent_rgb, ea_font, latin_font)
        cap_box = slide.shapes.add_textbox(vx, vy + img_h + int(Pt(3)), vw, cap_h)
        _populate_caption_frame(
            cap_box.text_frame, [(cap_line, 0)], font_pt=cap_pt,
            ea_font=ea_font, latin_font=latin_font, color_rgb=muted_rgb, space_after_pt=1.0, line_spacing=1.18, min_pt_floor=10.0,
        )

    # 5. Speaker notes patch on edit_in_place
    _, cur_title = _resolve_best_slide_title(slide)
    cur_bullets: list[str] = []
    def _all_slide_shapes(shapes: Any):
        for item in shapes:
            yield item
            if item.shape_type == MSO_SHAPE_TYPE.GROUP:
                yield from _all_slide_shapes(item.shapes)
    for shp in _all_slide_shapes(slide.shapes):
        if getattr(shp, "has_text_frame", False) and not (getattr(shp, "is_placeholder", False) and shp.placeholder_format.type in META_PH_TYPES):
            for p in shp.text_frame.paragraphs:
                pt = p.text.strip()
                if pt and pt != cur_title:
                    cur_bullets.append(pt)
    existing_notes = slide.notes_slide.notes_text_frame.text.strip() if (slide.has_notes_slide and slide.notes_slide.notes_text_frame) else ""
    onscreen = (cur_title + "\n" + "\n".join(cur_bullets)).strip()
    existing_bad = (
        len(existing_notes) < 25
        or compute_text_jaccard(onscreen, existing_notes) >= 0.45
        or bool(find_repeated_bullet_lines(cur_bullets, existing_notes))
    )
    moved_notes = _moved_to_notes(s_spec, cur_bullets, lang_is_zh)
    if moved_notes and existing_notes and "speaker_notes" not in s_spec and not existing_bad:
        if slide.notes_slide.notes_text_frame is not None and moved_notes not in existing_notes:
            slide.notes_slide.notes_text_frame.text = existing_notes + "\n" + moved_notes
    elif "speaker_notes" in s_spec or existing_bad:
        has_any_vis = resolved_vis is not None or any(
            getattr(sh_obj, "has_chart", False)
            or getattr(sh_obj, "has_table", False)
            or sh_obj.shape_type in (MSO_SHAPE_TYPE.GROUP, MSO_SHAPE_TYPE.PICTURE)
            or hasattr(sh_obj, "image")
            for sh_obj in slide.shapes
        )
        new_notes = _compose_speaker_notes(
            s_spec, onscreen, cur_bullets,
            has_visual=has_any_vis, lang_is_zh=lang_is_zh, allocated_seconds=allocated_seconds,
        )
        if slide.notes_slide.notes_text_frame is not None:
            slide.notes_slide.notes_text_frame.text = new_notes


def verify_saved_pptx_integrity(pptx_path: Path) -> dict[str, Any]:
    """Reopen saved `.pptx` and verify OPC `.rels`, XML `r:*` bindings, unique shape IDs, and internal slide links."""
    errors: list[str] = []
    try:
        with zipfile.ZipFile(pptx_path, "r") as zf:
            names = set(zf.namelist())
            rels_by_owner: dict[str, dict[str, tuple[str, bool]]] = {}
            for rel_file in [n for n in names if n.endswith(".rels")]:
                if rel_file == "_rels/.rels":
                    owner = ""
                    base_dir = ""
                elif "/_rels/" in rel_file:
                    dir_part, rel_bn = rel_file.split("/_rels/", 1)
                    owner = f"{dir_part}/{rel_bn[:-5]}"
                    base_dir = dir_part
                else:
                    owner = ""
                    base_dir = posixpath.dirname(rel_file)
                root = etree.fromstring(zf.read(rel_file))
                rmap: dict[str, tuple[str, bool]] = {}
                for rel in root:
                    rid = str(rel.get("Id") or "")
                    is_ext = (rel.get("TargetMode") == "External")
                    tgt = str(rel.get("Target") or "")
                    if not is_ext and tgt:
                        norm = tgt.lstrip("/") if tgt.startswith("/") else posixpath.normpath(posixpath.join(base_dir, tgt))
                        if norm not in names:
                            errors.append(f"Missing OPC target: {rel_file} ({rid}) -> '{norm}'")
                        rmap[rid] = (norm, False)
                    else:
                        rmap[rid] = (tgt, True)
                rels_by_owner[owner] = rmap

            # Active slide XML filenames from presentation.xml
            active_slide_parts: set[str] = set()
            if "ppt/presentation.xml" in names:
                pres_root = etree.fromstring(zf.read("ppt/presentation.xml"))
                pres_rels = rels_by_owner.get("ppt/presentation.xml", {})
                sld_id_lst = pres_root.find(f"{{{PML_NS}}}sldIdLst")
                if sld_id_lst is not None:
                    for sld_el in sld_id_lst:
                        rid = sld_el.get(f"{{{REL_NS}}}id") or ""
                        if rid not in pres_rels:
                            errors.append(f"presentation.xml sldId references unbound rId '{rid}'")
                        else:
                            active_slide_parts.add(pres_rels[rid][0])

            # Check every slide, chart, and notes XML part for unbound `r:*` attributes, duplicate cNvPr IDs, and dead slide links
            rel_prefix = f"{{{REL_NS}}}"
            for xml_name in sorted(names):
                if not xml_name.endswith(".xml") or not xml_name.startswith("ppt/"):
                    continue
                if not any(xml_name.startswith(p) for p in ("ppt/slides/", "ppt/charts/", "ppt/notesSlides/")):
                    continue
                xroot = etree.fromstring(zf.read(xml_name))
                part_rels = rels_by_owner.get(xml_name, {})

                if xml_name.startswith("ppt/slides/slide"):
                    seen_cnv_ids: set[int] = set()
                    for node in xroot.iter():
                        if isinstance(node.tag, str) and node.tag.endswith("cNvPr") and node.get("id") is not None:
                            try:
                                cid = int(node.get("id"))
                                if cid in seen_cnv_ids:
                                    errors.append(f"{xml_name}: duplicate shape cNvPr id={cid}")
                                seen_cnv_ids.add(cid)
                            except ValueError:
                                errors.append(f"{xml_name}: non-integer cNvPr id={node.get('id')!r}")

                for node in xroot.iter():
                    for attr_k, attr_v in node.attrib.items():
                        if attr_k.startswith(rel_prefix) and attr_v:
                            if attr_v not in part_rels:
                                errors.append(f"{xml_name}: unbound relationship attribute {attr_k}={attr_v!r}")
                            else:
                                tgt_norm, is_ext = part_rels[attr_v]
                                if not is_ext and tgt_norm.startswith("ppt/slides/slide") and xml_name.startswith("ppt/slides/slide"):
                                    if tgt_norm not in active_slide_parts:
                                        errors.append(f"{xml_name}: internal slide link points to unretained slide '{tgt_norm}'")

        prs = Presentation(str(pptx_path))
        for idx, sl in enumerate(prs.slides, 1):
            _ = sl.slide_layout.name
            _ = sl.slide_layout.slide_master
    except Exception as exc:
        errors.append(f"PPTX reopen exception: {exc}")
        return {"passed": False, "slide_count": 0, "errors": errors}

    return {
        "passed": len(errors) == 0 and len(prs.slides) > 0,
        "slide_count": len(prs.slides),
        "errors": errors,
    }


def _build_scoped_visual_lookup(paper_bundle: dict[str, Any] | None) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    by_doc_and_id: dict[tuple[str, str], dict[str, Any]] = {}
    by_short_id: dict[str, list[dict[str, Any]]] = {}
    if not isinstance(paper_bundle, dict):
        return by_doc_and_id, by_short_id

    for v in list(paper_bundle.get("figures", [])) + list(paper_bundle.get("tables", [])) + list(paper_bundle.get("equations", [])):
        vid = str(v.get("id") or v.get("equation_id") or "").strip()
        scoped = str(v.get("scoped_id") or "").strip()
        did = str(v.get("doc_id") or "").strip()
        sp = str(v.get("source_path") or "").strip()
        if vid:
            by_short_id.setdefault(vid.lower(), []).append(v)
            if did:
                by_doc_and_id[(did.lower(), vid.lower())] = v
            if sp:
                by_doc_and_id[(sp.lower(), vid.lower())] = v
                by_doc_and_id[(Path(sp).name.lower(), vid.lower())] = v
        if scoped:
            by_short_id.setdefault(scoped.lower(), []).append(v)
            if did:
                by_doc_and_id[(did.lower(), scoped.lower())] = v
    return by_doc_and_id, by_short_id


def _resolve_visual_for_slide(
    s_spec: dict[str, Any],
    by_doc_and_id: dict[tuple[str, str], dict[str, Any]],
    by_short_id: dict[str, list[dict[str, Any]]],
    slide_idx: int,
    change_records: list[dict[str, Any]],
    uncertainty: list[dict[str, Any]],
) -> dict[str, Any] | None:
    vis_raw = s_spec.get("visual")
    if not isinstance(vis_raw, dict):
        return None

    vid = str(vis_raw.get("visual_id") or vis_raw.get("figure_id") or vis_raw.get("table_id") or "").strip()
    doc_hint = str(vis_raw.get("doc_id") or vis_raw.get("source_file") or "").strip()
    candidates=list(by_short_id.get(vid.lower(),[])) if vid else []
    def binding_warning(kind,why):
        uncertainty.append({"issue_type":kind,"slide_number":slide_idx,"visual_id":vid,
                            "document":doc_hint,"detail":why})
    def matches(v,hint):
        h=str(hint).strip().casefold()
        source=str(v.get("source_path") or "")
        return bool(h) and h in (str(v.get("doc_id") or "").casefold(),source.casefold(),Path(source).name.casefold())
    ref_v={}
    if candidates:
        if not doc_hint and "::" not in vid and len(candidates)>1:
            # A comparison page can cite several papers. Only a link to this
            # particular figure or table can resolve its duplicate short id.
            hints={str(link.get("doc_id") or link.get("source_file") or "").strip()
                   for link in s_spec.get("evidence_links",[]) if isinstance(link,dict)
                   and str(link.get("figure_or_table_id") or "").strip().lower().split("::")[-1]==vid.lower()}
            hints.discard("")
            if len(hints)==1:
                doc_hint=next(iter(hints))
        available=[v for v in candidates if not doc_hint or matches(v,doc_hint)]
        if len(available)!=1:
            binding_warning("unresolved_visual_source","No unique match. Specify doc_id and figure/table id from the evidence index.")
            return None
        ref_v=available[0]
    elif vid and ("::" in vid or (doc_hint and by_short_id and not vis_raw.get("image_path") and not vis_raw.get("table_rows"))):
        binding_warning("unresolved_visual_source","This scoped figure or table is absent from the source inventory.")
        return None
    img_p=str(vis_raw.get("image_path") or ref_v.get("crop_path") or "").strip()
    t_rows=vis_raw.get("table_rows") or vis_raw.get("rows") or ref_v.get("structured_rows")
    authoritative=ref_v.get("structured_rows")
    # Any exact, non-duplicated subset of source rows with its original
    # header is a valid excerpt. Never silently permute values across models.
    if authoritative and t_rows:
        from collections import Counter
        def row_tuple(row):
            return tuple(" ".join(str(cell).split()) for cell in row)
        if (row_tuple(t_rows[0])!=row_tuple(authoritative[0]) or
            bool(Counter(map(row_tuple,t_rows[1:]))-Counter(map(row_tuple,authoritative[1:])))):
            t_rows=authoritative
            binding_warning("source_table_restored","The requested table differs from the indexed source. Check the original PDF and match rows by headers.")
    source_crop=str(ref_v.get("crop_path") or "").strip()
    if source_crop and Path(source_crop).is_file() and img_p!=source_crop:
        if not Path(img_p).is_file() or Path(img_p).read_bytes()!=Path(source_crop).read_bytes():
            binding_warning("source_crop_restored","The requested image differed from the indexed source crop. Verify its caption.")
            img_p=source_crop
    if ref_v.get("page") and vis_raw.get("page") and str(ref_v["page"])!=str(vis_raw["page"]):
        binding_warning("source_page_restored","The plan page differed from the source index. Check the printed page numbering.")
    if ref_v and not authoritative and t_rows:
        binding_warning("unverified_visual_table","A table cannot replace a bound image without indexed source values.")
        t_rows=None
    if ref_v and ref_v.get("structured_rows") and not source_crop:
        img_p=""
    if ref_v and (uncertainty and uncertainty[-1].get("slide_number")==slide_idx and
                  uncertainty[-1].get("issue_type","").startswith("source_")):
        change_records.append({"stage":"visual_source_reconciliation","slide_number":slide_idx,
                               "detail":"Restored indexed source content for "+str(ref_v.get("scoped_id") or vid)})
    ref_ek = ref_v.get("evidence_kind")
    req_ek = vis_raw.get("evidence_kind")

    # Block undocumented promotion of schematic/prior-work/unverified visuals to `experimental_data`!
    if ref_ek in ("schematic_conceptual", "prior_work_baseline", "setup_or_taxonomy") and req_ek == "experimental_data" and not vis_raw.get("override_reason"):
        ev_kind = str(ref_ek)
        change_records.append({
            "stage": "evidence_kind_guard",
            "slide_number": slide_idx,
            "detail": f"Preserved source classification '{ref_ek}' on '{vid}' (blocked undocumented empirical override).",
        })
    elif req_ek:
        ev_kind = str(req_ek)
    elif ref_ek:
        ev_kind = str(ref_ek)
    else:
        # Unknown custom images default to `unverified`, NEVER `experimental_data`!
        ev_kind = "unverified"

    v_type = str(vis_raw.get("visual_type") or ("native_table" if (t_rows and not img_p) else "figure_image"))
    eff_vid = str(ref_v.get("scoped_id") or vid or (Path(img_p).stem if img_p else "Table"))
    disp_vid = str(ref_v.get("id") or vid or (Path(img_p).stem if img_p else "Table"))

    if t_rows and (v_type == "native_table" or (len(t_rows) <= 9 and max(len(r) for r in t_rows) <= 7 and not vis_raw.get("prefer_image"))):
        return {
            "mode": "native_table",
            "visual_id": disp_vid,
            "scoped_visual_id": eff_vid,
            "doc_id": ref_v.get("doc_id"),
            "source_path": ref_v.get("source_path"),
            "rows": t_rows,
            "evidence_kind": ev_kind,
            "display_caption": vis_raw.get("display_caption"),
            "caption": str(vis_raw.get("caption") or ref_v.get("caption") or disp_vid),
            "page": ref_v.get("page") or vis_raw.get("page"),
            "bbox": ref_v.get("crop_bbox") or vis_raw.get("bbox"),
        }
    if img_p and Path(img_p).is_file():
        return {
            "mode": "image",
            "visual_id": disp_vid,
            "scoped_visual_id": eff_vid,
            "doc_id": ref_v.get("doc_id"),
            "source_path": ref_v.get("source_path") or img_p,
            "image_path": Path(img_p),
            "evidence_kind": ev_kind,
            "display_caption": vis_raw.get("display_caption"),
            "caption": str(vis_raw.get("caption") or ref_v.get("caption") or disp_vid),
            "page": ref_v.get("page") or vis_raw.get("page"),
            "bbox": ref_v.get("crop_bbox") or vis_raw.get("bbox"),
        }
    if vid or img_p:
        uncertainty.append({
            "issue_type": "missing_or_unextractable_visual_asset",
            "slide_number": slide_idx,
            "visual_id": vid or img_p,
            "detail": f"Slide {slide_idx} requested visual '{vid or img_p}' without a valid image or structured table; rendered prose substitution honestly.",
        })
    return None


def build_editable_deck(
    deck_spec: dict[str, Any],
    output_pptx: Path,
    evidence_map_json: Path,
    evidence_map_md: Path,
    template_pptx: Path | None = None,
    starting_deck_pptx: Path | None = None,
    paper_bundle: dict[str, Any] | None = None,
    constraints: dict[str, Any] | None = None,
    strict_authored_spec: bool = False,
) -> dict[str, Any]:
    """Validate and compile `deck_spec` into an editable `.pptx` + verified ground-truth `slide_evidence_map`."""
    output_pptx.parent.mkdir(parents=True, exist_ok=True)
    change_records: list[dict[str, Any]] = []
    uncertainty: list[dict[str, Any]] = []

    has_tmpl = bool(template_pptx and template_pptx.is_file())
    has_start = bool(starting_deck_pptx and starting_deck_pptx.is_file())
    two_distinct_pptx = bool(has_tmpl and has_start and template_pptx.resolve() != starting_deck_pptx.resolve())  # type: ignore[union-attr]

    start_diag_for_val = inspect_pptx_file(starting_deck_pptx) if has_start else None  # type: ignore[arg-type]
    val_rep = load_and_validate_deck_spec(
        deck_spec,
        constraints=constraints,
        starting_deck_profile=start_diag_for_val,
        paper_bundle=paper_bundle,
        is_recovery_draft=(not strict_authored_spec),
    )
    if not val_rep["valid"]:
        err_msg = "; ".join(f"{b['pointer'] or '<root>'}: {b['message']}" for b in val_rep["blocking"])
        if strict_authored_spec:
            raise ValueError(f"Deck plan failed pre-compilation validation: {err_msg}")
        for b in val_rep["blocking"]:
            uncertainty.append({"issue_type": "draft_plan_validation_warning", **b})
        active_spec = copy.deepcopy(deck_spec)
    else:
        active_spec = val_rep["normalized_spec"]  # type: ignore[assignment]
        for w in val_rep["warnings"]:
            change_records.append({"stage": "plan_validation_warning", "detail": f"{w['pointer']}: {w['message']}"})

    base_pptx: Path | None = template_pptx if has_tmpl else (starting_deck_pptx if has_start else None)
    if has_start and not two_distinct_pptx:
        change_records.append({
            "stage": "template_inheritance",
            "detail": f"Opened starting deck '{starting_deck_pptx.name}' directly for in-package slide & master preservation.",  # type: ignore[union-attr]
        })
    elif two_distinct_pptx:
        change_records.append({
            "stage": "two_pptx_retemplate_init",
            "detail": f"Target template='{template_pptx.name}', starting deck='{starting_deck_pptx.name}'; migrating native objects with aspect-ratio lock & ID mapping.",  # type: ignore[union-attr]
        })

    lang_is_zh = str(active_spec.get("language", "zh")).lower().startswith("zh")
    slides_spec: list[dict[str, Any]] = list(active_spec.get("slides") or [])
    target_count = int(active_spec.get("target_slide_count") or len(slides_spec) or 1)

    in_place_same_pkg = bool(has_start and not two_distinct_pptx)
    retained_orig_slides: dict[int, tuple[Any, Any]] = {}
    external_src_prs: Presentation | None = None
    external_src_slides: list[Any] = []
    opc_memo: dict[Any, Any] = {}
    opc_counter: list[int] = [0]

    if two_distinct_pptx:
        try:
            external_src_prs = Presentation(str(starting_deck_pptx))
            external_src_slides = list(external_src_prs.slides)
        except Exception as exc:
            uncertainty.append({
                "issue_type": "starting_deck_open_failed",
                "source": str(starting_deck_pptx),
                "detail": f"Failed to open starting_deck_pptx ({exc}).",
            })

    used_fallback_master = False
    if base_pptx is not None:
        try:
            prs = Presentation(str(base_pptx))
            requested_keep: set[int] = set()
            if in_place_same_pkg:
                orig_slides_list = list(prs.slides)
                orig_sld_ids = list(prs.slides._sldIdLst)
                for s_sp in slides_spec:
                    op = str(s_sp.get("operation") or "").lower()
                    src_no = s_sp.get("source_slide_number")
                    if op in ("keep", "edit_in_place") and _is_strict_int(src_no) and 1 <= int(src_no) <= len(orig_slides_list):
                        if int(src_no) not in requested_keep:
                            requested_keep.add(int(src_no))
                            retained_orig_slides[int(src_no)] = (orig_slides_list[int(src_no) - 1], orig_sld_ids[int(src_no) - 1])
            removed_n = _clean_all_slides_preserving_masters(prs, keep_indices_1based=requested_keep)
            change_records.append({
                "stage": "master_init",
                "detail": (
                    f"Loaded base PPTX '{base_pptx.name}' (masters={len(prs.slide_masters)}); "
                    f"retained {len(requested_keep)} slides in-package and cleared {removed_n} sample/unreferenced slides."
                ),
            })
        except Exception as exc:
            prs = _create_fallback_academic_widescreen_prs()
            used_fallback_master = True
            retained_orig_slides.clear()
            uncertainty.append({
                "issue_type": "template_open_failed_used_fallback",
                "source": str(base_pptx),
                "detail": f"Could not open supplied PPTX ({exc}); generated 16:9 editable fallback master.",
            })
    else:
        prs = _create_fallback_academic_widescreen_prs()
        used_fallback_master = True
        change_records.append({
            "stage": "master_init",
            "detail": "No external template .pptx supplied; initialized clean 16:9 editable academic master.",
        })

    sw, sh = int(prs.slide_width), int(prs.slide_height)
    all_lays_tuples = _iter_all_layouts(prs)
    all_layouts_flat = [t[2] for t in all_lays_tuples]
    layouts_meta: list[dict[str, Any]] = []
    layout_part_to_m_idx: dict[str, int] = {}
    for idx, m_idx, lay in all_lays_tuples:
        cm = _categorize_layout(lay, sw, sh)
        cm["layout_index"] = idx
        cm["master_index"] = m_idx
        layouts_meta.append(cm)
        layout_part_to_m_idx[str(lay.part.partname)] = m_idx

    themes_by_master = [extract_theme_profile_for_master(m) for m in prs.slide_masters]

    def _style_for_layout(lay_obj: Any) -> tuple[str, str | None, RGBColor, RGBColor]:
        m_i = layout_part_to_m_idx.get(str(lay_obj.part.partname), 0)
        th = themes_by_master[m_i] if 0 <= m_i < len(themes_by_master) else (themes_by_master[0] if themes_by_master else {})
        ea_f = th.get("minor_ea") or th.get("major_ea") or "Noto Sans CJK SC"
        lat_f = th.get("minor_latin") if used_fallback_master else None
        acc_c = _hex_to_rgb((th.get("colors") or {}).get("accent1") or (th.get("colors") or {}).get("dk2"), (27, 54, 93))
        mut_c = _hex_to_rgb((th.get("colors") or {}).get("dk2"), (71, 85, 105))
        return ea_f, lat_f, acc_c, mut_c

    by_doc_and_id, by_short_id = _build_scoped_visual_lookup(paper_bundle)
    footer_text = str(active_spec.get("footer_text") or active_spec.get("deck_title") or "")[:48]
    total_slides = len(slides_spec)

    # Pre-resolve visuals and pre-allocate ALL destination slides FIRST so internal slide-to-slide hyperlinks map accurately!
    resolved_visuals_per_slide: list[dict[str, Any] | None] = []
    preallocated_entries: list[dict[str, Any]] = []
    slide_part_map: dict[str, Any] = {}

    for idx, s_spec in enumerate(slides_spec, 1):
        role = str(s_spec.get("narrative_role") or ("cover" if idx == 1 else "content"))
        req_op = str(s_spec.get("operation") or "add").lower()
        src_no = s_spec.get("source_slide_number")
        # On pure `keep`, never resolve/attach a new external visual (kept slides are read-only!)
        r_vis = None if req_op == "keep" else _resolve_visual_for_slide(s_spec, by_doc_and_id, by_short_id, idx, change_records, uncertainty)
        if strict_authored_spec and r_vis is None and any(
                e.get("slide_number")==idx and e.get("issue_type")=="unresolved_visual_source" for e in uncertainty):
            raise ValueError(f"Slide {idx}: disambiguate the visual using a matching doc_id and its indexed visual_id.")
        resolved_visuals_per_slide.append(r_vis)

        if _is_strict_int(src_no) and int(src_no) in retained_orig_slides and req_op in ("keep", "edit_in_place"):
            slide, orig_sld_id = retained_orig_slides.pop(int(src_no))
            preallocated_entries.append({
                "branch": "same_pkg",
                "slide": slide,
                "sld_id": orig_sld_id,
                "layout": slide.slide_layout,
                "lmeta": _categorize_layout(slide.slide_layout, sw, sh),
                "src_no": int(src_no),
            })
        elif (
            two_distinct_pptx
            and external_src_prs is not None
            and _is_strict_int(src_no)
            and 1 <= int(src_no) <= len(external_src_slides)
            and req_op in ("keep", "edit_in_place")
        ):
            src_slide = external_src_slides[int(src_no) - 1]
            # Count actual rich objects & text regions on `src_slide` instead of passing `has_visual=True` blindly!
            src_has_rich = any(
                getattr(sh_o, "has_chart", False)
                or getattr(sh_o, "has_table", False)
                or sh_o.shape_type in (MSO_SHAPE_TYPE.GROUP, MSO_SHAPE_TYPE.PICTURE)
                or hasattr(sh_o, "image")
                for sh_o in src_slide.shapes
            ) or (r_vis is not None)
            src_t, _ = _resolve_best_slide_title(src_slide)
            src_body_cnt = sum(
                1 for sh_o in src_slide.shapes
                if sh_o != src_t and getattr(sh_o, "is_placeholder", False)
                and sh_o.placeholder_format.type not in META_PH_TYPES
                and getattr(sh_o, "has_text_frame", False) and sh_o.text_frame.text.strip()
            )
            pref_lay = s_spec.get("layout_preference")
            layout, lmeta = _select_layout_for_slide(
                all_layouts_flat, layouts_meta,
                role=role,
                has_visual=src_has_rich,
                layout_pref=pref_lay,
                required_body_count=max(1, src_body_cnt),
                title_text=str(s_spec.get("assertion_title") or ""),
            )
            slide = prs.slides.add_slide(layout)
            sld_id = prs.slides._sldIdLst[-1]
            slide_part_map[str(src_slide.part.partname)] = slide.part
            preallocated_entries.append({
                "branch": "cross_pkg",
                "slide": slide,
                "src_slide": src_slide,
                "sld_id": sld_id,
                "layout": layout,
                "lmeta": lmeta,
                "src_no": int(src_no),
            })
        else:
            layout, lmeta = _select_layout_for_slide(
                all_layouts_flat, layouts_meta,
                role=role,
                has_visual=(r_vis is not None),
                layout_pref=s_spec.get("layout_preference"),
                title_text=str(s_spec.get("assertion_title") or ""),
            )
            slide = prs.slides.add_slide(layout)
            sld_id = prs.slides._sldIdLst[-1]
            preallocated_entries.append({
                "branch": "authored_new",
                "slide": slide,
                "sld_id": sld_id,
                "layout": layout,
                "lmeta": lmeta,
                "src_no": int(src_no) if _is_strict_int(src_no) else None,
            })

    evidence_rows: list[dict[str, Any]] = []
    final_sld_id_order: list[Any] = [e["sld_id"] for e in preallocated_entries]
    original_to_final_map: list[dict[str, Any]] = []

    for idx, (s_spec, alloc_entry, resolved_vis) in enumerate(zip(slides_spec, preallocated_entries, resolved_visuals_per_slide), 1):
        role = str(s_spec.get("narrative_role") or ("cover" if idx == 1 else "content"))
        req_op = str(s_spec.get("operation") or "add").lower()
        alloc_sec = int(s_spec.get("allocated_seconds") or max(10, round((float(active_spec.get("duration_minutes") or total_slides) * 60.0) / max(1, total_slides))))
        slide = alloc_entry["slide"]
        layout = alloc_entry["layout"]
        lmeta = alloc_entry["lmeta"]
        src_no = alloc_entry["src_no"]
        branch = alloc_entry["branch"]
        ea_font, latin_font, accent_rgb, muted_rgb = _style_for_layout(layout)

        if branch == "same_pkg":
            if req_op == "keep":
                exec_op = "keep"
                pres_mode = "same_package_readonly"
                change_records.append({
                    "stage": "in_place_slide_kept_readonly",
                    "slide_number": idx,
                    "source_slide_number": src_no,
                    "requested_operation": req_op,
                    "executed_operation": exec_op,
                    "preservation_mode": pres_mode,
                    "detail": f"Preserved original slide {src_no} -> final slide {idx} read-only (slide & notes parts untouched).",
                })
            else:
                exec_op = "edit_in_place"
                pres_mode = "same_package_targeted_edit"
                _apply_targeted_in_place_edits(
                    slide=slide,
                    s_spec=s_spec,
                    sw=sw,
                    sh=sh,
                    ea_font=ea_font,
                    latin_font=latin_font,
                    accent_rgb=accent_rgb,
                    muted_rgb=muted_rgb,
                    resolved_vis=resolved_vis,
                    lang_is_zh=lang_is_zh,
                    change_records=change_records,
                    slide_idx=idx,
                    allocated_seconds=alloc_sec,
                )
                change_records.append({
                    "stage": "in_place_slide_edited",
                    "slide_number": idx,
                    "source_slide_number": src_no,
                    "requested_operation": req_op,
                    "executed_operation": exec_op,
                    "preservation_mode": pres_mode,
                    "detail": f"Applied targeted in-place edits on original slide {src_no} -> final slide {idx}.",
                })

            original_to_final_map.append({
                "source_slide_number": src_no,
                "final_slide_number": idx,
                "requested_operation": req_op,
                "executed_operation": exec_op,
                "preservation_mode": pres_mode,
            })
            evidence_rows.append({
                "slide_number": idx,
                "source_slide_number": src_no,
                "operation": exec_op,
                "requested_operation": req_op,
                "executed_operation": exec_op,
                "preservation_mode": pres_mode,
                "narrative_role": role,
                "layout_used": layout.name,
                "core_claim": str(s_spec.get("assertion_title") or s_spec.get("title") or ""),
                "bullet_count": 0,
                "visual_id": (resolved_vis["visual_id"] if resolved_vis else None),
                "scoped_visual_id": (resolved_vis["scoped_visual_id"] if resolved_vis else None),
                "visual_mode": (resolved_vis["mode"] if resolved_vis else "in_place_preserved"),
                "evidence_kind": (resolved_vis["evidence_kind"] if resolved_vis else str(s_spec.get("evidence_kind") or "preserved_from_starting_deck")),
                "allocated_seconds": alloc_sec,
                "evidence_links": list(s_spec.get("evidence_links") or []),
                "speaker_notes_jaccard": 0.0,
                "uncertainty_notes": str(s_spec.get("uncertainty_notes") or ""),
            })
            continue

        if branch == "cross_pkg" and external_src_prs is not None:
            src_slide = alloc_entry["src_slide"]
            sx = float(sw) / max(1.0, float(external_src_prs.slide_width))
            sy = float(sh) / max(1.0, float(external_src_prs.slide_height))
            mig_res = _migrate_starting_slide_onto_template_slide(
                src_slide=src_slide,
                dst_slide=slide,
                dst_prs=prs,
                sx=sx,
                sy=sy,
                opc_memo=opc_memo,
                opc_counter=opc_counter,
                slide_part_map=slide_part_map,
                ea_font=ea_font,
                preserve_notes=True,
            )
            for mw in mig_res["warnings"]:
                uncertainty.append({"issue_type": "cross_package_migration_note", "slide_number": idx, "detail": mw})

            if req_op == "edit_in_place":
                _apply_targeted_in_place_edits(
                    slide=slide,
                    s_spec=s_spec,
                    sw=sw,
                    sh=sh,
                    ea_font=ea_font,
                    latin_font=latin_font,
                    accent_rgb=accent_rgb,
                    muted_rgb=muted_rgb,
                    resolved_vis=resolved_vis,
                    lang_is_zh=lang_is_zh,
                    change_records=change_records,
                    slide_idx=idx,
                    shape_id_map=mig_res["source_shape_to_dest_map"],
                    ph_id_map=mig_res["source_ph_to_dest_map"],
                    allocated_seconds=alloc_sec,
                )
                exec_op = "retemplated_edit_in_place"
                pres_mode = "cross_package_migrated_edit"
            else:
                exec_op = "retemplated_keep"
                pres_mode = "cross_package_migrated_keep"

            # Populate target template meta placeholders (footer/slide number) when empty
            for ph in list(slide.placeholders):
                pht = ph.placeholder_format.type
                if pht == PP_PLACEHOLDER.FOOTER and ph.has_text_frame and footer_text and not ph.text_frame.text.strip():
                    _populate_text_frame(ph.text_frame, [(footer_text, 0)], font_pt=10.0, ea_font=ea_font, space_after_pt=0.0, min_pt_floor=9.0)
                elif pht == PP_PLACEHOLDER.SLIDE_NUMBER and ph.has_text_frame and not ph.text_frame.text.strip():
                    _populate_text_frame(ph.text_frame, [(f"{idx} / {total_slides}", 0)], font_pt=10.0, ea_font=ea_font, align=PP_ALIGN.RIGHT, space_after_pt=0.0, min_pt_floor=9.0)

            original_to_final_map.append({
                "source_slide_number": src_no,
                "final_slide_number": idx,
                "requested_operation": req_op,
                "executed_operation": exec_op,
                "preservation_mode": pres_mode,
                "migrated_objects": mig_res["copied_counts"],
                "source_shape_to_dest_map": {str(k): v for k, v in mig_res["source_shape_to_dest_map"].items()},
                "source_ph_to_dest_map": {str(k): v for k, v in mig_res["source_ph_to_dest_map"].items()},
            })
            change_records.append({
                "stage": "two_pptx_slide_migration",
                "slide_number": idx,
                "source_slide_number": src_no,
                "requested_operation": req_op,
                "executed_operation": exec_op,
                "preservation_mode": pres_mode,
                "detail": f"Migrated starting slide {src_no} -> template layout '{layout.name}' ({mig_res['copied_counts']}).",
            })
            evidence_rows.append({
                "slide_number": idx,
                "source_slide_number": src_no,
                "operation": exec_op,
                "requested_operation": req_op,
                "executed_operation": exec_op,
                "preservation_mode": pres_mode,
                "narrative_role": role,
                "layout_used": layout.name,
                "core_claim": str(s_spec.get("assertion_title") or s_spec.get("title") or ""),
                "bullet_count": 0,
                "visual_id": (resolved_vis["visual_id"] if resolved_vis else None),
                "scoped_visual_id": (resolved_vis["scoped_visual_id"] if resolved_vis else None),
                "visual_mode": (resolved_vis["mode"] if resolved_vis else "retemplated_preserved"),
                "evidence_kind": (resolved_vis["evidence_kind"] if resolved_vis else str(s_spec.get("evidence_kind") or "preserved_from_starting_deck")),
                "source_shape_to_dest_map": {str(k): v for k, v in mig_res["source_shape_to_dest_map"].items()},
                "allocated_seconds": alloc_sec,
                "evidence_links": list(s_spec.get("evidence_links") or []),
                "speaker_notes_jaccard": 0.0,
                "uncertainty_notes": str(s_spec.get("uncertainty_notes") or ""),
            })
            continue

        # Branch C: Authored new / replaced / split slide built directly on target template placeholders
        title_str = str(s_spec.get("assertion_title") or s_spec.get("title") or f"Slide {idx}").strip()
        title_ph = slide.shapes.title
        if title_ph is None and lmeta["title_idxs"]:
            title_ph = _get_slide_placeholder_by_idx(slide, lmeta["title_idxs"][0])

        title_bottom_emu = int(sh * 0.19)
        if title_ph is not None and title_ph.has_text_frame:
            tx, ty, tw, th = resolve_shape_bbox(title_ph, layout, sw, sh)
            if role != "cover" and (ty > int(sh * 0.28) or tw < int(sw * 0.50)):
                # Reposition bottom/sidebar photo-caption title into a clean top assertion-headline bar
                tx, ty, tw, th = int(sw * 0.06), int(sh * 0.04), int(sw * 0.88), int(sh * 0.13)
                title_ph.left, title_ph.top, title_ph.width, title_ph.height = tx, ty, tw, th
            pref_t_pt = 28.0 if role == "cover" else 23.5
            floor_t_pt = 21.0 if role == "cover" else 19.5
            t_pt, req_th, fits_t = choose_fitted_font_pt(
                [(title_str, 0)], tw, th, preferred_pt=pref_t_pt, floor_pt=floor_t_pt, line_spacing=1.15, space_after_pt=2.0,
            )
            if not fits_t and req_th > th and role != "cover":
                # Expand shallow title placeholder slightly and push body_top down so zero title clipping occurs!
                new_th = min(int(sh * 0.24), req_th + int(Pt(4)))
                title_ph.left, title_ph.top, title_ph.width, title_ph.height = tx, ty, tw, new_th
                th = new_th
            _populate_text_frame(
                title_ph.text_frame, [(title_str, 0)], font_pt=t_pt, ea_font=ea_font, latin_font=latin_font,
                bold_first=True, color_rgb=(accent_rgb if used_fallback_master else None),
                space_after_pt=2.0, line_spacing=1.15, min_pt_floor=floor_t_pt,
            )
            title_bottom_emu = max(int(sh * 0.15), int(ty + th + Inches(0.08)))
        else:
            tb_h = int(sh * 0.14)
            t_pt, req_th, fits_t = choose_fitted_font_pt([(title_str, 0)], int(sw * 0.88), tb_h, 23.5, 19.5, 1.15, 2.0)
            if not fits_t and req_th > tb_h:
                tb_h = min(int(sh * 0.24), req_th + int(Pt(4)))
            tb = slide.shapes.add_textbox(int(sw * 0.06), int(sh * 0.04), int(sw * 0.88), tb_h)
            _populate_text_frame(
                tb.text_frame, [(title_str, 0)], font_pt=t_pt, ea_font=ea_font, latin_font=latin_font,
                bold_first=True, color_rgb=accent_rgb, space_after_pt=2.0, line_spacing=1.15, min_pt_floor=19.5,
            )
            title_bottom_emu = int(sh * 0.04) + tb_h + int(Inches(0.08))
            change_records.append({
                "stage": "sparse_layout_title_fallback",
                "slide_number": idx,
                "detail": f"Layout '{layout.name}' had no TITLE placeholder; inserted bounded editable title frame.",
            })

        bullets_norm, trim_logs = _normalize_bullets(list(s_spec.get("bullets") or []), lang_is_zh=lang_is_zh)
        for tl in trim_logs:
            change_records.append({"stage": "density_guard", "slide_number": idx, "detail": tl})

        visual_placement_meta: dict[str, Any] | None = None

        if role == "cover":
            sub_txt = str(s_spec.get("subtitle") or "").strip()
            if bullets_norm and not sub_txt:
                sub_txt = " | ".join(b[0] for b in bullets_norm[:3])
            sub_ph = _get_slide_placeholder_by_idx(slide, lmeta["subtitle_idxs"][0]) if lmeta["subtitle_idxs"] else (
                _get_slide_placeholder_by_idx(slide, lmeta["content_idxs"][0]) if lmeta["content_idxs"] else None
            )
            if sub_txt:
                if sub_ph is not None and sub_ph.has_text_frame:
                    _, _, sbw, sbh = resolve_shape_bbox(sub_ph, layout, sw, sh)
                    s_pt, _, _ = choose_fitted_font_pt([(sub_txt, 0)], sbw, sbh, 16.0, 12.0, 1.2, 3.0)
                    _populate_text_frame(
                        sub_ph.text_frame, [(sub_txt, 0)], font_pt=s_pt, ea_font=ea_font,
                        latin_font=latin_font, color_rgb=(muted_rgb if used_fallback_master else None),
                        space_after_pt=3.0, min_pt_floor=11.5,
                    )
                else:
                    stb = slide.shapes.add_textbox(int(sw * 0.10), int(sh * 0.56), int(sw * 0.80), int(sh * 0.16))
                    _populate_text_frame(
                        stb.text_frame, [(sub_txt, 0)], font_pt=16.0, ea_font=ea_font,
                        latin_font=latin_font, color_rgb=muted_rgb, align=PP_ALIGN.CENTER, min_pt_floor=11.5,
                    )
        else:
            content_phs = [
                ph for ph in (_get_slide_placeholder_by_idx(slide, pidx) for pidx in lmeta["content_idxs"])
                if ph is not None and ph.has_text_frame
            ]
            # Clean unused shallow subheader/caption placeholders (`Comparison` headers, `Picture with Caption` bottom strip)
            for sc_idx in lmeta.get("small_caption_idxs", []):
                sc_ph = _get_slide_placeholder_by_idx(slide, sc_idx)
                if sc_ph is not None:
                    try:
                        sc_ph._element.getparent().remove(sc_ph._element)
                    except Exception:
                        pass
            pic_phs = [
                ph for ph in (_get_slide_placeholder_by_idx(slide, pidx) for pidx in lmeta["picture_idxs"])
                if ph is not None
            ]
            table_phs = [
                ph for ph in (_get_slide_placeholder_by_idx(slide, pidx) for pidx in lmeta["table_idxs"])
                if ph is not None
            ]

            safe_bottom = int(sh * 0.90)
            body_top = max(title_bottom_emu, int(sh * 0.20))
            avail_h = max(int(Inches(2.2)), safe_bottom - body_top)

            def _ensure_box_below_expanded_title(shp_box: Any) -> tuple[int, int, int, int]:
                bx, by, bw, bh = resolve_shape_bbox(shp_box, layout, sw, sh)
                if by < title_bottom_emu:
                    delta = title_bottom_emu - by
                    by = title_bottom_emu
                    bh = max(int(Inches(1.6)), bh - delta)
                    shp_box.left, shp_box.top, shp_box.width, shp_box.height = bx, by, bw, bh
                return bx, by, bw, bh

            if resolved_vis is None:
                if content_phs:
                    b_ph = content_phs[0]
                    for extra_ph in content_phs[1:] + pic_phs + table_phs:
                        try:
                            extra_ph._element.getparent().remove(extra_ph._element)
                        except Exception:
                            pass
                    _, _, bw, bh = _ensure_box_below_expanded_title(b_ph)
                    b_pt, _, fits_b = choose_fitted_font_pt(bullets_norm or [("—", 0)], bw, bh, preferred_pt=18.0, floor_pt=14.0)
                    if not fits_b and len(bullets_norm) > 3:
                        dropped_b = bullets_norm.pop()
                        change_records.append({
                            "stage": "positive_fit_trim",
                            "slide_number": idx,
                            "detail": f"Shifted 4th bullet to speaker notes to guarantee >=14pt fit in narrow layout: '{dropped_b[0][:36]}'",
                        })
                        b_pt, _, _ = choose_fitted_font_pt(bullets_norm, bw, bh, preferred_pt=17.0, floor_pt=14.0)
                    _populate_text_frame(
                        b_ph.text_frame, bullets_norm, font_pt=b_pt, ea_font=ea_font, latin_font=latin_font, space_after_pt=5.5,
                    )
                else:
                    tb = slide.shapes.add_textbox(int(sw * 0.06), body_top, int(sw * 0.88), avail_h)
                    b_pt, _, _ = choose_fitted_font_pt(bullets_norm or [("—", 0)], int(sw * 0.88), avail_h, 18.0, 14.0)
                    _populate_text_frame(
                        tb.text_frame, bullets_norm, font_pt=b_pt, ea_font=ea_font, latin_font=latin_font, space_after_pt=5.5,
                    )
            else:
                badge = _format_evidence_badge(resolved_vis["evidence_kind"], lang_is_zh)
                raw_cap = re.sub(r"\s+", " ", _caption_text(resolved_vis,lang_is_zh)).strip()
                cap_line = _caption_for_fit(badge, raw_cap)
                # Figure-dominant width ratio (56% visual) for `key_results` empirical figures!
                fig_dom = (role == "key_results" and resolved_vis["mode"] == "image")
                left_ratio = 0.41 if fig_dom else 0.46

                def _fit_bullets_into_box(target_tf_shp: Any, bw_emu: int, bh_emu: int) -> None:
                    nonlocal bullets_norm
                    b_pt, _, fits_b = choose_fitted_font_pt(bullets_norm or [("—", 0)], bw_emu, bh_emu, 17.0, 14.0, 1.22, 4.5)
                    while not fits_b and len(bullets_norm) > 2:
                        moved = bullets_norm.pop()
                        change_records.append({
                            "stage": "positive_fit_trim",
                            "slide_number": idx,
                            "detail": f"Shifted secondary bullet to speaker notes to prevent overflow in {bw_emu // EMU_PER_PT}pt column: '{moved[0][:34]}'",
                        })
                        b_pt, _, fits_b = choose_fitted_font_pt(bullets_norm, bw_emu, bh_emu, 16.0, 14.0, 1.22, 4.0)
                    _populate_text_frame(target_tf_shp.text_frame, bullets_norm, font_pt=b_pt, ea_font=ea_font, latin_font=latin_font, space_after_pt=4.5)

                def _compute_vis_and_cap_heights(total_vh: int, col_vw: int) -> tuple[int, int, float]:
                    c_pt, req_ch, _ = choose_fitted_font_pt(
                        [(cap_line, 0)], col_vw, max(int(Pt(48)), int(total_vh * 0.36)),
                        preferred_pt=11.0, floor_pt=10.0, line_spacing=1.18, space_after_pt=1.0,
                    )
                    ch = min(int(total_vh * 0.42), max(int(Pt(38)), req_ch + int(Pt(8))))
                    ih = max(int(Pt(48)), total_vh - ch - int(Pt(6)))
                    return ih, ch, c_pt

                if (pic_phs or table_phs):
                    v_ph = (table_phs[0] if (resolved_vis["mode"] == "native_table" and table_phs) else (pic_phs[0] if pic_phs else table_phs[0]))
                    b_ph = content_phs[0] if content_phs else None
                    for extra_ph in (content_phs[1:] if b_ph else []) + [p for p in (pic_phs + table_phs) if p != v_ph]:
                        try:
                            extra_ph._element.getparent().remove(extra_ph._element)
                        except Exception:
                            pass

                    margin_x = int(sw * 0.06)
                    total_w = int(sw * 0.88)
                    gap = int(sw * 0.028)
                    left_w = int((total_w - gap) * left_ratio)
                    right_w = total_w - left_w - gap
                    vx = margin_x + left_w + gap
                    vy = body_top
                    vw = right_w
                    vh = avail_h

                    if b_ph is not None:
                        b_ph.left, b_ph.top, b_ph.width, b_ph.height = margin_x, body_top, left_w, avail_h
                        _fit_bullets_into_box(b_ph, left_w, avail_h)
                    else:
                        tb = slide.shapes.add_textbox(margin_x, body_top, left_w, avail_h)
                        _fit_bullets_into_box(tb, left_w, avail_h)

                    img_h, cap_h, cap_pt = _compute_vis_and_cap_heights(vh, vw)
                    if resolved_vis["mode"] == "image":
                        visual_placement_meta = _place_aspect_locked_image(
                            slide, resolved_vis["image_path"], vx, vy, vw, img_h,
                            pic_placeholder=(v_ph if v_ph in pic_phs else None),
                        )
                    else:
                        t_ph_use = v_ph if v_ph in table_phs else None
                        if t_ph_use is None:
                            try:
                                v_ph._element.getparent().remove(v_ph._element)
                            except Exception:
                                pass
                        visual_placement_meta = _place_native_editable_table(
                            slide, resolved_vis["rows"], vx, vy, vw, img_h, accent_rgb, ea_font, latin_font,
                            table_placeholder=t_ph_use,
                        )
                    cap_box = slide.shapes.add_textbox(vx, vy + img_h + int(Pt(3)), vw, cap_h)
                    _populate_caption_frame(
                        cap_box.text_frame, [(cap_line, 0)], font_pt=cap_pt, ea_font=ea_font,
                        latin_font=latin_font, color_rgb=muted_rgb, space_after_pt=1.0, line_spacing=1.18, min_pt_floor=10.0,
                    )

                elif len(content_phs) >= 2:
                    b_ph = content_phs[0]
                    r_ph = content_phs[1]
                    for extra_ph in content_phs[2:]:
                        try:
                            extra_ph._element.getparent().remove(extra_ph._element)
                        except Exception:
                            pass
                    bx, by, bw, bh = _ensure_box_below_expanded_title(b_ph)
                    vx, vy, vw, vh = _ensure_box_below_expanded_title(r_ph)
                    if fig_dom and vx > bx:
                        # Rebalance 50/50 two-column placeholders into 41% assertion bullets / 56% dominant empirical plot!
                        span_w = (vx + vw) - bx
                        gap = max(int(sw * 0.022), vx - (bx + bw))
                        new_bw = int((span_w - gap) * left_ratio)
                        new_vw = span_w - gap - new_bw
                        b_ph.left, b_ph.top, b_ph.width, b_ph.height = bx, by, new_bw, bh
                        bw, vx, vw = new_bw, bx + new_bw + gap, new_vw

                    _fit_bullets_into_box(b_ph, bw, bh)
                    img_h, cap_h, cap_pt = _compute_vis_and_cap_heights(vh, vw)
                    r_ph.left = vx
                    r_ph.top = vy + img_h + int(Pt(3))
                    r_ph.width = vw
                    r_ph.height = cap_h
                    _populate_caption_frame(
                        r_ph.text_frame, [(cap_line, 0)], font_pt=cap_pt, ea_font=ea_font,
                        latin_font=latin_font, color_rgb=(muted_rgb if used_fallback_master else None),
                        space_after_pt=1.0, line_spacing=1.18, min_pt_floor=10.0,
                    )
                    if resolved_vis["mode"] == "image":
                        visual_placement_meta = _place_aspect_locked_image(slide, resolved_vis["image_path"], vx, vy, vw, img_h)
                    else:
                        visual_placement_meta = _place_native_editable_table(
                            slide, resolved_vis["rows"], vx, vy, vw, img_h, accent_rgb, ea_font, latin_font,
                        )

                elif len(content_phs) == 1:
                    b_ph = content_phs[0]
                    orig_x, orig_y, orig_w, orig_h = _ensure_box_below_expanded_title(b_ph)
                    gap = int(sw * 0.025)
                    left_w = int((orig_w - gap) * left_ratio)
                    right_w = orig_w - left_w - gap
                    b_ph.left, b_ph.top, b_ph.width, b_ph.height = orig_x, orig_y, left_w, orig_h
                    _fit_bullets_into_box(b_ph, left_w, orig_h)

                    vx = orig_x + left_w + gap
                    vy = orig_y
                    img_h, cap_h, cap_pt = _compute_vis_and_cap_heights(orig_h, right_w)
                    if resolved_vis["mode"] == "image":
                        visual_placement_meta = _place_aspect_locked_image(slide, resolved_vis["image_path"], vx, vy, right_w, img_h)
                    else:
                        visual_placement_meta = _place_native_editable_table(
                            slide, resolved_vis["rows"], vx, vy, right_w, img_h, accent_rgb, ea_font, latin_font,
                        )
                    cap_box = slide.shapes.add_textbox(vx, vy + img_h + int(Pt(3)), right_w, cap_h)
                    _populate_caption_frame(
                        cap_box.text_frame, [(cap_line, 0)], font_pt=cap_pt, ea_font=ea_font,
                        latin_font=latin_font, color_rgb=muted_rgb, space_after_pt=1.0, line_spacing=1.18, min_pt_floor=10.0,
                    )
                    change_records.append({
                        "stage": "single_body_placeholder_split",
                        "slide_number": idx,
                        "detail": f"Split single '{layout.name}' content placeholder into left bullets ({int(left_ratio * 100)}%) and right visual+caption.",
                    })
                else:
                    margin_x = int(sw * 0.06)
                    total_w = int(sw * 0.88)
                    gap = int(sw * 0.028)
                    left_w = int((total_w - gap) * left_ratio)
                    right_w = total_w - left_w - gap
                    tb = slide.shapes.add_textbox(margin_x, body_top, left_w, avail_h)
                    _fit_bullets_into_box(tb, left_w, avail_h)

                    vx = margin_x + left_w + gap
                    img_h, cap_h, cap_pt = _compute_vis_and_cap_heights(avail_h, right_w)
                    if resolved_vis["mode"] == "image":
                        visual_placement_meta = _place_aspect_locked_image(slide, resolved_vis["image_path"], vx, body_top, right_w, img_h)
                    else:
                        visual_placement_meta = _place_native_editable_table(
                            slide, resolved_vis["rows"], vx, body_top, right_w, img_h, accent_rgb, ea_font, latin_font,
                        )
                    cap_box = slide.shapes.add_textbox(vx, body_top + img_h + int(Pt(3)), right_w, cap_h)
                    _populate_caption_frame(
                        cap_box.text_frame, [(cap_line, 0)], font_pt=cap_pt, ea_font=ea_font,
                        latin_font=latin_font, color_rgb=muted_rgb, space_after_pt=1.0, line_spacing=1.18, min_pt_floor=10.0,
                    )

                if visual_placement_meta and visual_placement_meta.get("excerpt_applied"):
                    change_records.append({
                        "stage": "table_excerpt_applied",
                        "slide_number": idx,
                        "excerpt_details": visual_placement_meta.get("excerpt_details"),
                        "detail": f"Slide {idx} table excerpted with visible '…' markers ({visual_placement_meta.get('excerpt_details')}).",
                    })

        # Populate Footer / Slide Number placeholders present on the slide
        for ph in list(slide.placeholders):
            pht = ph.placeholder_format.type
            if pht == PP_PLACEHOLDER.FOOTER and ph.has_text_frame and footer_text:
                if not ph.text_frame.text.strip():
                    _populate_text_frame(ph.text_frame, [(footer_text, 0)], font_pt=10.0, ea_font=ea_font, space_after_pt=0.0, min_pt_floor=9.0)
            elif pht == PP_PLACEHOLDER.SLIDE_NUMBER and ph.has_text_frame:
                if not ph.text_frame.text.strip():
                    _populate_text_frame(ph.text_frame, [(f"{idx} / {total_slides}", 0)], font_pt=10.0, ea_font=ea_font, align=PP_ALIGN.RIGHT, space_after_pt=0.0, min_pt_floor=9.0)
            elif pht == PP_PLACEHOLDER.DATE and ph.has_text_frame:
                if not ph.text_frame.text.strip():
                    ph.text_frame.clear()

        slide_onscreen_txt = title_str + "\n" + "\n".join(b[0] for b in bullets_norm)
        notes_str = _compose_speaker_notes(
            s_spec, slide_onscreen_txt, ([sub_txt] if role == "cover" else [b[0] for b in bullets_norm]),
            has_visual=(resolved_vis is not None), lang_is_zh=lang_is_zh, allocated_seconds=alloc_sec,
        )
        if slide.notes_slide.notes_text_frame is not None:
            slide.notes_slide.notes_text_frame.text = notes_str

        if src_no is not None:
            original_to_final_map.append({
                "source_slide_number": src_no,
                "final_slide_number": idx,
                "requested_operation": req_op,
                "executed_operation": req_op,
                "preservation_mode": "authored_new",
            })

        if s_spec.get("adaptation_action"):
            change_records.append({
                "stage": "slide_authoring",
                "slide_number": idx,
                "action": str(s_spec["adaptation_action"]),
                "detail": f"Slide {idx} ({role}): '{title_str[:48]}'",
            })

        evidence_rows.append({
            "slide_number": idx,
            "source_slide_number": src_no,
            "operation": req_op,
            "requested_operation": req_op,
            "executed_operation": req_op,
            "preservation_mode": "authored_new",
            "narrative_role": role,
            "layout_used": layout.name,
            "core_claim": title_str,
            "bullet_count": len(bullets_norm),
            "visual_id": resolved_vis["visual_id"] if resolved_vis else None,
            "scoped_visual_id": resolved_vis["scoped_visual_id"] if resolved_vis else None,
            "placed_visual_shape_id": (visual_placement_meta or {}).get("shape_id"),
            "visual_mode": resolved_vis["mode"] if resolved_vis else "none",
            "evidence_kind": resolved_vis["evidence_kind"] if resolved_vis else "prose_synthesis",
            "allocated_seconds": alloc_sec,
            "evidence_links": list(s_spec.get("evidence_links") or []),
            "speaker_notes_jaccard": compute_text_jaccard(slide_onscreen_txt, notes_str),
            "uncertainty_notes": str(s_spec.get("uncertainty_notes") or ""),
        })

    # Enforce exact final slide order in `_sldIdLst` and clean custom-show/section references
    if final_sld_id_order and len(final_sld_id_order) == len(prs.slides._sldIdLst):
        sld_id_lst = prs.slides._sldIdLst
        for el in list(sld_id_lst):
            sld_id_lst.remove(el)
        for el in final_sld_id_order:
            sld_id_lst.append(el)
    _purge_stale_slide_id_references(prs)

    prs.save(str(output_pptx))

    # Post-save semantic integrity check + ground-truth readback!
    integrity = verify_saved_pptx_integrity(output_pptx)
    if not integrity["passed"]:
        for i_err in integrity["errors"]:
            uncertainty.append({"issue_type": "post_save_package_integrity_error", "detail": i_err})
        if strict_authored_spec:
            raise RuntimeError(f"Saved PPTX failed semantic package integrity verification: {integrity['errors']}")

    try:
        saved_diag = inspect_pptx_file(output_pptx)
        for r_idx, row in enumerate(evidence_rows):
            if r_idx < len(saved_diag["existing_slides"]):
                sd = saved_diag["existing_slides"][r_idx]
                row["slide_xml_id"] = sd["slide_xml_id"]
                row["layout_used"] = sd["layout_name"]
                row["master_index"] = sd.get("master_index", 0)
                if sd["title"]:
                    row["core_claim"] = sd["title"]
                row["bullet_count"] = len(sd["bullets"])
                row["saved_objects"] = {
                    "charts": sd["chart_count"],
                    "groups": sd["group_count"],
                    "tables": sd["table_count"],
                    "images": sd["image_count"],
                }
                has_saved_visual = bool(sd["chart_count"] or sd["group_count"] or sd["table_count"] or sd["image_count"])
                if row["requested_operation"] == "keep":
                    # Never report an unplaced requested visual on a `keep` slide!
                    row["visual_id"] = "preserved_native_visual" if has_saved_visual else None
                    row["visual_mode"] = "in_place_preserved" if has_saved_visual else "none"
                elif not row["visual_id"] and has_saved_visual:
                    row["visual_id"] = "preserved_native_visual"
                elif row["visual_id"] and not has_saved_visual:
                    row["visual_id"] = None
                    row["visual_mode"] = "none"
                on_txt = (sd["title"] + "\n" + "\n".join(sd["bullets"])).strip()
                row["speaker_notes_jaccard"] = compute_text_jaccard(on_txt, sd["speaker_notes"]) if sd["speaker_notes"] else 0.0
    except Exception as exc:
        uncertainty.append({"issue_type": "post_save_readback_warning", "detail": str(exc)})

    total_alloc_sec = sum(int(r.get("allocated_seconds") or 60) for r in evidence_rows)
    est_minutes = round(total_alloc_sec / 60.0, 2)

    ev_payload = {
        "deck_title": active_spec.get("deck_title", ""),
        "output_pptx": str(output_pptx),
        "package_integrity": integrity,
        "template_inherited_from": str(base_pptx) if base_pptx else None,
        "starting_deck_adapted_from": str(starting_deck_pptx) if has_start else None,
        "two_pptx_retemplated": two_distinct_pptx,
        "used_fallback_master": used_fallback_master,
        "slide_count": len(evidence_rows),
        "target_slide_count": target_count,
        "audience": active_spec.get("audience"),
        "duration_minutes": active_spec.get("duration_minutes"),
        "total_allocated_seconds": total_alloc_sec,
        "estimated_speaking_minutes": est_minutes,
        "original_to_final_slide_map": original_to_final_map,
        "slides": evidence_rows,
        "change_records": change_records,
        "uncertainty": uncertainty,
    }
    evidence_map_json.parent.mkdir(parents=True, exist_ok=True)
    evidence_map_json.write_text(json.dumps(ev_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    md_lines = [
        f"# Slide-to-Paper Evidence Map: {active_spec.get('deck_title', '')}",
        "",
        f"- **Editable Deck**: `{output_pptx.name}` ({len(evidence_rows)} slides)",
        f"- **Template Inherited**: `{base_pptx.name if base_pptx else 'Built-in 16:9 Academic Fallback'}`",
        f"- **Target Audience / Time**: `{active_spec.get('audience', 'N/A')}` / `{active_spec.get('duration_minutes', 'N/A')} min` (`{total_alloc_sec}s` planned)",
        "",
        "| Slide | Op (`Mode`) | Role | Layout | Core Assertion | Visual & Kind | Paper Source Locator | Time (s) | Notes Jaccard |",
        "|---:|---|---|---|---|---|---|---:|---:|",
    ]
    for r in evidence_rows:
        locs = "; ".join(
            f"{e.get('section', '')} p.{e.get('page', '?')}"
            + (f" ({e.get('figure_or_table_id')})" if e.get("figure_or_table_id") else "")
            for e in r["evidence_links"][:3] if isinstance(e, dict)
        ) or "—"
        v_desc = f"`{r['visual_id']}` ({r['evidence_kind']})" if r["visual_id"] else "`text_only`"
        claim_esc = r["core_claim"].replace("|", "\\|")
        locs_esc = locs.replace("|", "\\|")
        op_desc = f"`{r['executed_operation']}` (`{r['preservation_mode']}`)"
        md_lines.append(
            f"| {r['slide_number']} | {op_desc} | `{r['narrative_role']}` | {r['layout_used']} | {claim_esc} | {v_desc} | {locs_esc} | {r['allocated_seconds']} | {r['speaker_notes_jaccard']:.2f} |"
        )
    evidence_map_md.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    return ev_payload


def main() -> int:
    ap = argparse.ArgumentParser(description="Inspect templates/starting decks and build master-inheriting academic PPTX (v3.0)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ins = sub.add_parser("inspect")
    p_ins.add_argument("--pptx", type=Path, required=True)
    p_ins.add_argument("--out", type=Path, required=True)
    p_ins.add_argument("--media-dir", type=Path, default=None)

    p_val = sub.add_parser("validate-spec")
    p_val.add_argument("--spec", type=Path, required=True)
    p_val.add_argument("--starting-deck", type=Path, default=None)
    p_val.add_argument("--paper-evidence", type=Path, default=None)

    p_bld = sub.add_parser("build")
    p_bld.add_argument("--spec", type=Path, required=True)
    p_bld.add_argument("--output-pptx", type=Path, required=True)
    p_bld.add_argument("--template", type=Path, default=None)
    p_bld.add_argument("--starting-deck", type=Path, default=None)
    p_bld.add_argument("--paper-evidence", type=Path, default=None)
    p_bld.add_argument("--evidence-json", type=Path, required=True)
    p_bld.add_argument("--evidence-md", type=Path, required=True)

    args = ap.parse_args()
    if args.cmd == "inspect":
        info = inspect_pptx_file(args.pptx, media_out_dir=args.media_dir)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({
            "pptx_path": info["pptx_path"],
            "aspect_ratio_label": info["aspect_ratio_label"],
            "master_count": info["master_count"],
            "layout_count": info["layout_count"],
            "existing_slide_count": info["existing_slide_count"],
            "output_json": str(args.out),
        }, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "validate-spec":
        sd_prof = inspect_pptx_file(args.starting_deck) if (args.starting_deck and args.starting_deck.is_file()) else None
        pb = json.loads(args.paper_evidence.read_text(encoding="utf-8")) if (args.paper_evidence and args.paper_evidence.is_file()) else None
        rep = load_and_validate_deck_spec(args.spec, starting_deck_profile=sd_prof, paper_bundle=pb)
        print(json.dumps({k: v for k, v in rep.items() if k != "normalized_spec"}, ensure_ascii=False, indent=2))
        return 0 if rep["valid"] else 2
    if args.cmd == "build":
        pb = json.loads(args.paper_evidence.read_text(encoding="utf-8")) if (args.paper_evidence and args.paper_evidence.is_file()) else None
        sd_prof = inspect_pptx_file(args.starting_deck) if (args.starting_deck and args.starting_deck.is_file()) else None
        val = load_and_validate_deck_spec(args.spec, starting_deck_profile=sd_prof, paper_bundle=pb)
        if not val["valid"]:
            print(json.dumps({"status": "validation_failed", "blocking": val["blocking"]}, ensure_ascii=False, indent=2))
            return 2
        res = build_editable_deck(
            deck_spec=val["normalized_spec"],  # type: ignore[arg-type]
            output_pptx=args.output_pptx,
            evidence_map_json=args.evidence_json,
            evidence_map_md=args.evidence_md,
            template_pptx=args.template,
            starting_deck_pptx=args.starting_deck,
            paper_bundle=pb,
            strict_authored_spec=True,
        )
        print(json.dumps({
            "status": "built",
            "output_pptx": res["output_pptx"],
            "slide_count": res["slide_count"],
            "package_integrity_passed": res["package_integrity"]["passed"],
            "used_fallback_master": res["used_fallback_master"],
            "change_records_count": len(res["change_records"]),
            "uncertainty_count": len(res["uncertainty"]),
        }, ensure_ascii=False, indent=2))
        return 0 if res["package_integrity"]["passed"] else 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
