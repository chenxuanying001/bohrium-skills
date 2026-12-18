#!/usr/bin/env python3
"""Surgical In-Place PPTX Editor, Native Chart Updater & Lossless OPC Template Rebinder (v4.0).

Key v4.0 upgrades (closing Codex v3 P0.1, P0.2, P0.3 & P1.1 findings):
1. Original-Identity First Execution + Monotonic High-Water Slide IDs:
   - Executes ALL surgical operations against the original deck's `slide_id` and `shape_id` addresses FIRST.
   - Allocates newly inserted `<p:sldId id="...">` strictly above the session high-water mark (including deleted IDs)
     so `compute_deck_diff` never conflates a deleted slide and a newly inserted slide.
   - Supports `slide_alias` on `insert_slide` for downstream operations in the same edit plan.
2. Relationship-Aware Lossless OPC Transplant (`opc_transplant_to_template`):
   - Runs AFTER surgical edits when rebinding onto a target `template.pptx`.
   - Transplants `<p:cSld>` XML, recursively cloning non-layout OPC parts (embedded images, native charts +
     `.xlsx` workbooks, SmartArt `diagrams/*`, media, external hyperlinks), remapping internal slide-to-slide
     hyperlinks, remapping compatible placeholder `idx`s (materializing geometry if target layout omits a slot),
     scaling coordinates with aspect-locked visuals when slide dimensions differ, and preserving speaker notes +
     extra notes graphics, sections, and custom shows.
3. `<a:br>` & `<a:fld>` Boundary-Safe Single-Pass Paragraph Replacement:
   - Splits `<a:p>` children at `<a:br>` soft breaks and `<a:fld>` fields so `"9" + <a:br/> + "1"` NEVER matches `"91"`.
   - Preserves field elements on field-only paragraphs and enforces expected match counts (rejecting silent 0-match ops).
4. Native Chart XML + Embedded `.xlsx` Workbook Updates (`update_chart_data` / `chart_updates`):
   - Updates `<c:numCache>` AND the embedded `.xlsx` worksheet cell, verifying cache == workbook agreement on reopen.
5. Strict Visual & Merge Safety + Full Reference Graph Reconciliation:
   - Never deletes native tables on `replace_figure` unless `allow_replace_table=True`; requires explicit selector
     when multiple content pictures exist; supports group-child pictures preserving crop, rotation, and z-order;
     removes captions ONLY by explicit `caption_shape_id`.
   - Requires explicit `secondary_objects_policy` (`"carry"` or `"drop_authorized"`) on `merge_slides` when the
     secondary slide holds tables, charts, SmartArt, images, or groups.
   - Reconciles sections, custom shows (pruning empty containers), and incoming internal slide hyperlinks after
     deletions/reorders, and refreshes slide counters only in `<a:fld type="slidenum">`, `SLIDE_NUMBER` placeholders,
     or explicit delimited footer counters (`| k / N`).
"""
from __future__ import annotations

import argparse
import copy
import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any

from lxml import etree  # type: ignore
from PIL import Image  # type: ignore
from pptx import Presentation  # type: ignore
from pptx.enum.shapes import MSO_SHAPE_TYPE  # type: ignore
from pptx.opc.package import PartFactory  # type: ignore
from pptx.opc.packuri import PackURI  # type: ignore
from pptx.util import Pt  # type: ignore

from deck_builder import (
    BOLD_SPAN_RE,
    MIN_BODY_PT,
    MIN_SUBBODY_PT,
    MIN_TABLE_PT,
    MIN_TITLE_PT,
    PICTURE_ONLY_TOKENS,
    VISUAL_ONLY_TOKENS,
    add_slide_collision_safe,
    choose_fitting_font_pt,
    cleanup_presentation_slide_refs,
    clear_all_slides_preserve_masters,
    emu_to_pt,
    measure_native_table_fit,
    place_academic_table,
    place_aspect_locked_figure,
    populate_slide_from_spec,
    pt_to_emu,
    select_slide_layout,
    verify_pptx_zip_integrity,
    write_speaker_notes_safe,
)
from deck_diff import compute_deck_diff, format_diff_markdown, record_version_snapshot, sha256_file
from source_ingestor import col_letters_to_idx, extract_notes_text, inspect_pptx, parse_a1_coord

NS_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
NS_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
NS_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
NS_C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"

SUPPORTED_CHART_TAGS = {
    "barChart",
    "bar3DChart",
    "lineChart",
    "line3DChart",
    "pieChart",
    "pie3DChart",
    "doughnutChart",
    "areaChart",
    "area3DChart",
    "radarChart",
    "scatterChart",
}

# Only matches explicit delimited footer counters (`| 2 / 6`, `Slide 2 of 6`, `第 2 / 6 页`), NEVER bare `12/128`!
DELIMITED_FOOTER_COUNTER_RE = re.compile(
    r"((?:\|\s*|Slide\s+|Page\s+|第\s*))(\d{1,3})(\s*(?:/|of)\s*)(\d{1,3})((?:\s*页)?\s*)$",
    re.IGNORECASE,
)
PURE_SLIDENUM_PH_RE = re.compile(r"^(\s*)(\d{1,3})(\s*/\s*)(\d{1,3})(\s*)$")


def _clean_non_empty_str(val: Any) -> str:
    if val is None:
        return ""
    s = str(val).strip()
    return "" if s.lower() == "none" and val is None else s


def _iter_leaf_shapes(shapes: Any) -> list[Any]:
    out: list[Any] = []
    for shp in shapes:
        if shp.shape_type == MSO_SHAPE_TYPE.GROUP and hasattr(shp, "shapes"):
            out.extend(_iter_leaf_shapes(shp.shapes))
        else:
            out.append(shp)
    return out


def _iter_shapes_with_containers(shapes: Any, parent_group: Any = None) -> list[tuple[Any, Any, Any]]:
    """Yield `(shapes_collection, parent_group_or_None, shape)` across top-level and nested groups."""
    out: list[tuple[Any, Any, Any]] = []
    for shp in shapes:
        out.append((shapes, parent_group, shp))
        if shp.shape_type == MSO_SHAPE_TYPE.GROUP and hasattr(shp, "shapes"):
            out.extend(_iter_shapes_with_containers(shp.shapes, parent_group=shp))
    return out


def _clone_first_rpr(text_frame: Any) -> Any | None:
    """Clone the first available `<a:rPr>` element (stripping transient hyperlinks) to preserve font/theme color."""
    for para in text_frame.paragraphs:
        for run in para.runs:
            rpr = run._r.find(f"{NS_A}rPr")
            if rpr is not None:
                cloned = copy.deepcopy(rpr)
                for htag in ("hlinkClick", "hlinkHover"):
                    for hnode in list(cloned.findall(f"{NS_A}{htag}")):
                        cloned.remove(hnode)
                return cloned
    return None


def _write_runs_preserving_rpr(
    paragraph: Any,
    raw_text: str,
    template_rpr: Any | None,
    override_font_pt: float | None = None,
    force_bold: bool = False,
) -> None:
    """Write text supporting `**bold**` spans while preserving cloned OOXML `<a:rPr>` theme/font properties."""
    for child in list(paragraph._p):
        local = child.tag.split("}")[-1] if "}" in child.tag else child.tag
        if local in {"r", "fld", "br"}:
            paragraph._p.remove(child)

    tokens = [tok for tok in BOLD_SPAN_RE.split(str(raw_text)) if tok] or [""]
    for tok in tokens:
        is_bold = tok.startswith("**") and tok.endswith("**") and len(tok) > 4
        clean_tok = tok[2:-2] if is_bold else tok
        run = paragraph.add_run()
        run.text = clean_tok
        if template_rpr is not None:
            existing_rpr = run._r.find(f"{NS_A}rPr")
            if existing_rpr is not None:
                run._r.remove(existing_rpr)
            run._r.insert(0, copy.deepcopy(template_rpr))
        if is_bold or force_bold:
            run.font.bold = True
        if override_font_pt is not None:
            run.font.size = Pt(override_font_pt)


def _apply_replacements_to_run_segment(
    run_elements: list[Any],
    pattern: re.Pattern[str],
    clean_map: dict[str, str],
    per_key_counts: dict[str, int],
) -> int:
    """Apply right-to-left single-pass replacements within ONE contiguous `<a:r>` segment (no breaks/fields inside)."""
    if not run_elements:
        return 0
    t_nodes = []
    texts = []
    for r_el in run_elements:
        t_el = r_el.find(f"{NS_A}t")
        if t_el is None:
            t_el = etree.SubElement(r_el, f"{NS_A}t")
            t_el.text = ""
        t_nodes.append(t_el)
        texts.append(t_el.text or "")

    full_orig = "".join(texts)
    if not full_orig:
        return 0
    matches = list(pattern.finditer(full_orig))
    if not matches:
        return 0

    spans: list[tuple[int, int]] = []
    pos = 0
    for rt in texts:
        spans.append((pos, pos + len(rt)))
        pos += len(rt)

    for m in reversed(matches):
        m_start, m_end = m.start(), m.end()
        matched_key = m.group(0)
        rep_str = clean_map[matched_key]
        per_key_counts[matched_key] = per_key_counts.get(matched_key, 0) + 1

        hit_indices = [i for i, (rs, re_pos) in enumerate(spans) if max(rs, m_start) < min(re_pos, m_end)]
        if not hit_indices:
            continue
        first_i = hit_indices[0]
        last_i = hit_indices[-1]
        if first_i == last_i:
            rs, _ = spans[first_i]
            cur_t = t_nodes[first_i].text or ""
            t_nodes[first_i].text = cur_t[: m_start - rs] + rep_str + cur_t[m_end - rs :]
        else:
            rs_first, _ = spans[first_i]
            rs_last, _ = spans[last_i]
            prefix = (t_nodes[first_i].text or "")[: m_start - rs_first]
            suffix = (t_nodes[last_i].text or "")[m_end - rs_last :]
            t_nodes[first_i].text = prefix + rep_str
            for mid_i in range(first_i + 1, last_i):
                t_nodes[mid_i].text = ""
            t_nodes[last_i].text = suffix

    return len(matches)


def _apply_single_pass_replacements_to_paragraph(
    para: Any,
    text_frame: Any,
    replacements: dict[str, str],
    per_key_counts: dict[str, int] | None = None,
) -> int:
    """Apply `replacements` in ONE pass, treating `<a:br>` and `<a:fld>` as hard boundaries and preserving `<a:fld>` nodes."""
    clean_map = {str(k): str(v) for k, v in replacements.items() if str(k)}
    if not clean_map:
        return 0
    key_counts = per_key_counts if per_key_counts is not None else {}
    sorted_keys = sorted(clean_map.keys(), key=len, reverse=True)
    pattern = re.compile("|".join(re.escape(k) for k in sorted_keys))

    total_hits = 0
    current_r_segment: list[Any] = []

    for child in list(para._p):
        local = child.tag.split("}")[-1] if "}" in child.tag else child.tag
        if local == "r":
            current_r_segment.append(child)
        elif local == "br":
            # Soft break: flush contiguous run segment so matches NEVER span across `<a:br>`!
            total_hits += _apply_replacements_to_run_segment(current_r_segment, pattern, clean_map, key_counts)
            current_r_segment = []
        elif local == "fld":
            # Field boundary: flush preceding runs, then inspect field's own `<a:t>` in-place WITHOUT erasing `<a:fld>`!
            total_hits += _apply_replacements_to_run_segment(current_r_segment, pattern, clean_map, key_counts)
            current_r_segment = []
            fld_t = child.find(f"{NS_A}t")
            if fld_t is not None and fld_t.text:
                orig_ft = fld_t.text

                def _sub_cb(m: re.Match[str]) -> str:
                    mk = m.group(0)
                    key_counts[mk] = key_counts.get(mk, 0) + 1
                    return clean_map[mk]

                new_ft, f_cnt = pattern.subn(_sub_cb, orig_ft)
                if f_cnt > 0:
                    fld_t.text = new_ft
                    total_hits += f_cnt
        elif local not in {"pPr", "endParaRPr"}:
            total_hits += _apply_replacements_to_run_segment(current_r_segment, pattern, clean_map, key_counts)
            current_r_segment = []

    total_hits += _apply_replacements_to_run_segment(current_r_segment, pattern, clean_map, key_counts)
    return total_hits


def _resolve_target_slide_index(
    prs: Presentation,
    op: dict[str, Any],
    prefix: str = "",
    alias_to_sid: dict[str, int] | None = None,
    step_no: int | None = None,
) -> int:
    """Resolve unique 0-based slide index by `[prefix_]slide_id`, `[prefix_]slide_alias`, `[prefix_]slide(_number)`, or `[prefix_]match_title`."""
    step_lbl = f"Step {step_no}: " if step_no is not None else ""
    id_key = f"{prefix}slide_id" if prefix else "slide_id"
    alias_key = f"{prefix}slide_alias" if prefix else "slide_alias"
    num_key = f"{prefix}slide" if prefix else "slide_number"
    title_key = f"{prefix}match_title" if prefix else "match_title"

    if op.get(alias_key) is not None:
        al = str(op[alias_key]).strip()
        if not alias_to_sid or al not in alias_to_sid:
            raise ValueError(f"{step_lbl}Unknown {alias_key}={al!r}; known aliases: {sorted((alias_to_sid or {}).keys())}")
        target_sid = alias_to_sid[al]
        for idx, s in enumerate(prs.slides):
            if int(s.slide_id) == target_sid:
                return idx
        raise ValueError(f"{step_lbl}{alias_key}={al!r} (slide_id={target_sid}) was already deleted.")

    if op.get(id_key) is not None:
        raw_id_val = op[id_key]
        if isinstance(raw_id_val, str) and not raw_id_val.strip().isdigit() and alias_to_sid and raw_id_val.strip() in alias_to_sid:
            target_sid = alias_to_sid[raw_id_val.strip()]
        else:
            target_sid = int(raw_id_val)
        for idx, s in enumerate(prs.slides):
            if int(s.slide_id) == target_sid:
                return idx
        raise ValueError(f"{step_lbl}{id_key}={target_sid} not found in deck (active slide_ids={[int(s.slide_id) for s in prs.slides]}).")

    if op.get(num_key) is not None:
        num = int(op[num_key])
        if 1 <= num <= len(prs.slides):
            return num - 1
        raise ValueError(f"{step_lbl}{num_key}={num} out of bounds (1..{len(prs.slides)}).")

    if op.get(title_key) is not None:
        needle = str(op[title_key]).strip().lower()
        if not needle:
            raise ValueError(f"{step_lbl}{title_key} must not be empty or whitespace.")
        hits = []
        for idx, s in enumerate(prs.slides):
            t = s.shapes.title.text.strip().lower() if s.shapes.title is not None else ""
            if not t:
                for shp in _iter_leaf_shapes(s.shapes):
                    if shp.has_text_frame and emu_to_pt(shp.top) < emu_to_pt(prs.slide_height) * 0.22:
                        cand_t = shp.text_frame.text.strip().lower()
                        if cand_t:
                            t = cand_t
                            break
            if needle in t:
                hits.append(idx)
        if not hits:
            raise ValueError(f"{step_lbl}No slide matching {title_key}={op[title_key]!r} found.")
        if len(hits) > 1:
            raise ValueError(f"{step_lbl}Ambiguous {title_key}={op[title_key]!r} matched multiple slides {[i + 1 for i in hits]}; use slide_id.")
        return hits[0]

    raise ValueError(f"{step_lbl}Edit operation requires '{id_key}', '{alias_key}', '{num_key}', or '{title_key}': {op}")


def _find_primary_body_shape(slide: Any, target_shape_id: int | None = None, target_ph_idx: int | None = None) -> Any | None:
    """Locate the target body text placeholder/shape (never selecting PICTURE/TABLE/FOOTER placeholders)."""
    if target_shape_id is not None:
        for shp in _iter_leaf_shapes(slide.shapes):
            if shp.shape_id == int(target_shape_id):
                if not shp.has_text_frame:
                    raise ValueError(f"Body target_shape_id={target_shape_id} ({shp.shape_type}) does not have a text_frame.")
                if shp.is_placeholder and any(k in str(shp.placeholder_format.type) for k in VISUAL_ONLY_TOKENS):
                    raise ValueError(f"Body target_shape_id={target_shape_id} is a visual placeholder ({shp.placeholder_format.type}).")
                return shp
        raise ValueError(f"Body target_shape_id={target_shape_id} not found on slide.")

    if target_ph_idx is not None:
        for ph in slide.placeholders:
            if int(ph.placeholder_format.idx) == int(target_ph_idx):
                if not ph.has_text_frame or any(k in str(ph.placeholder_format.type) for k in VISUAL_ONLY_TOKENS):
                    raise ValueError(f"Body placeholder_idx={target_ph_idx} is incompatible type {ph.placeholder_format.type}.")
                return ph
        raise ValueError(f"Body placeholder_idx={target_ph_idx} not found on slide.")

    title_id = slide.shapes.title.shape_id if slide.shapes.title is not None else -1
    best_ph = None
    best_ph_area = -1.0
    best_tb = None
    best_tb_area = -1.0

    for shp in slide.shapes:
        if shp.shape_id == title_id or not shp.has_text_frame:
            continue
        area = emu_to_pt(shp.width) * emu_to_pt(shp.height)
        if shp.is_placeholder:
            ptype = str(shp.placeholder_format.type)
            if any(k in ptype for k in ("FOOTER", "SLIDE_NUMBER", "DATE", "HEADER") + VISUAL_ONLY_TOKENS):
                continue
            if area > best_ph_area:
                best_ph_area = area
                best_ph = shp
        else:
            if emu_to_pt(shp.height) < 38.0:
                continue
            if area > best_tb_area:
                best_tb_area = area
                best_tb = shp
    return best_ph if best_ph is not None else best_tb


def _reconcile_slide_reference_graph(prs: Presentation) -> list[str]:
    """Reconcile sections, custom shows, and incoming internal slide hyperlinks against active slides & slide order."""
    warnings_out: list[str] = []
    active_sld_els = list(prs.slides._sldIdLst)
    active_sids = [int(el.id) for el in active_sld_els]
    active_sid_order = {sid: idx for idx, sid in enumerate(active_sids)}
    active_rids = {el.rId for el in active_sld_els}
    active_partnames = {str(s.part.partname) for s in prs.slides}

    root = prs._element

    # 1. Reconcile `<p14:section>` entries (remove deleted IDs, sort surviving IDs in presentation order, prune empty sections)
    for node in list(root.iter()):
        if node is prs.slides._sldIdLst:
            continue
        local = node.tag.split("}")[-1] if "}" in node.tag else node.tag
        if local == "sldIdLst" and node.getparent() is not None:
            surviving_children = []
            for ch in list(node):
                ch_local = ch.tag.split("}")[-1] if "}" in ch.tag else ch.tag
                if ch_local == "sldId":
                    sid_v = int(ch.get("id", "-1"))
                    if sid_v in active_sid_order:
                        surviving_children.append(ch)
                    node.remove(ch)
            surviving_children.sort(key=lambda el: active_sid_order[int(el.get("id", "0"))])
            for ch in surviving_children:
                node.append(ch)
        elif local == "sldLst" and node.getparent() is not None:
            for ch in list(node):
                rid_attr = next((v for k, v in ch.attrib.items() if k.endswith("id")), None)
                if rid_attr not in active_rids:
                    node.remove(ch)

    # Prune empty section / custom-show / ext containers
    for pass_local in ("sldIdLst", "section", "sectionLst", "sldLst", "custShow", "custShowLst", "ext", "extLst"):
        for node in list(root.iter()):
            if node is prs.slides._sldIdLst or node.getparent() is None:
                continue
            local = node.tag.split("}")[-1] if "}" in node.tag else node.tag
            if local != pass_local:
                continue
            if local in ("sldIdLst", "sldLst", "sectionLst", "custShowLst", "ext", "extLst") and len(node) == 0:
                node.getparent().remove(node)
            elif local == "section":
                if not any((ch.tag.split("}")[-1] == "sldIdLst" and len(ch) > 0) for ch in node):
                    node.getparent().remove(node)
            elif local == "custShow":
                if not any((ch.tag.split("}")[-1] == "sldLst" and len(ch) > 0) for ch in node):
                    node.getparent().remove(node)

    # 2. Reconcile incoming internal slide-to-slide hyperlinks on surviving slides
    for s_idx, slide in enumerate(prs.slides, start=1):
        dead_rids: set[str] = set()
        for rid, rel in list(slide.part.rels.items()):
            if not rel.is_external and "slide" in rel.reltype and "slideLayout" not in rel.reltype and "notesSlide" not in rel.reltype:
                if str(rel.target_part.partname) not in active_partnames:
                    dead_rids.add(rid)
        if dead_rids:
            for el in list(slide._element.iter()):
                el_local = el.tag.split("}")[-1] if "}" in el.tag else el.tag
                if el_local in {"hlinkClick", "hlinkHover"}:
                    r_val = el.get(f"{NS_R}id")
                    if r_val in dead_rids and el.getparent() is not None:
                        el.getparent().remove(el)
                        warnings_out.append(f"Removed broken internal slide hyperlink ({r_val}) on slide {s_idx} pointing to deleted slide.")
            for dr in dead_rids:
                slide.part.drop_rel(dr)

    return warnings_out


def _delete_slide_at_index(prs: Presentation, idx: int) -> int:
    sld_id_lst = prs.slides._sldIdLst
    sld_el = list(sld_id_lst)[idx]
    deleted_sid = int(sld_el.id)
    r_id = sld_el.rId
    prs.part.drop_rel(r_id)
    sld_id_lst.remove(sld_el)
    cleanup_presentation_slide_refs(prs, deleted_sid, r_id)
    return deleted_sid


def _clear_extra_paragraphs(text_frame: Any) -> None:
    while len(text_frame.paragraphs) > 1:
        p_el = text_frame.paragraphs[-1]._p
        p_el.getparent().remove(p_el)


def _resolve_merge_origin_coords(tbl: Any, row_idx: int, col_idx: int) -> tuple[int, int, Any]:
    """Validate `(row_idx, col_idx)` bounds and return `(origin_r, origin_c, origin_cell)`."""
    n_rows = len(tbl.rows)
    n_cols = len(tbl.columns)
    if not (0 <= row_idx < n_rows and 0 <= col_idx < n_cols):
        raise ValueError(f"Table cell ({row_idx}, {col_idx}) out of bounds for {n_rows}x{n_cols} table.")
    cell = tbl.cell(row_idx, col_idx)
    if not getattr(cell, "is_spanned", False):
        return row_idx, col_idx, cell
    for r in range(row_idx, -1, -1):
        for c in range(col_idx, -1, -1):
            cand = tbl.cell(r, c)
            if getattr(cand, "is_merge_origin", False):
                sw = int(getattr(cand, "span_width", 1) or 1)
                sh = int(getattr(cand, "span_height", 1) or 1)
                if r <= row_idx < r + sh and c <= col_idx < c + sw:
                    return r, c, cand
    return row_idx, col_idx, cell


def _update_xlsx_blob_numeric_cell(xlsx_blob, sheet_name, a1_coord, new_val, old_val):
    """Validate the source, update one worksheet value and keep unrelated OPC parts intact."""
    import posixpath, math
    parser=etree.XMLParser(resolve_entities=False,no_network=True)
    def parse(blob):
        return etree.fromstring(blob,parser)
    with zipfile.ZipFile(io.BytesIO(xlsx_blob)) as zin:
        parts={k:zin.read(k) for k in zin.namelist()}
        if len(parts)!=len(zin.namelist()):
            raise ValueError("Duplicate member in the embedded workbook.")
    names=parse(parts["xl/workbook.xml"]).findall(".//{*}sheet")
    sheets=[s for s in names if sheet_name==s.get("name") or (not sheet_name and len(names)==1)]
    if len(sheets)!=1:
        raise ValueError("Chart sheet missing or ambiguous. Recheck the series formula.")
    rid=sheets[0].get(f"{NS_R}id")
    links=[e for e in parse(parts["xl/_rels/workbook.xml.rels"]) if rid and e.get("Id")==rid
           and e.get("TargetMode")!="External" and e.get("Type","").endswith("/worksheet")]
    if len(links)!=1:
        raise ValueError("Workbook sheet has no unique internal target.")
    name=posixpath.normpath(posixpath.join("xl",links[0].get("Target"))).lstrip("/")
    if name not in parts or not name.startswith("xl/worksheets/"):
        raise ValueError("Chart references an unavailable worksheet.")
    def locate(data):
        sheet=parse(data)
        cells=[c for c in sheet.findall(".//{*}sheetData/{*}row/{*}c") if c.get("r")==a1_coord]
        if len(cells)!=1 or cells[0].get("t","n")!="n" or cells[0].find("{*}f") is not None:
            raise ValueError(f"{sheet_name}!{a1_coord} must be a single numeric input, not a formula.")
        val=cells[0].find("{*}v")
        if val is None or not val.text:
            raise ValueError(f"Missing value at {sheet_name}!{a1_coord}.")
        return sheet,val
    sheet,value=locate(parts[name])
    if not math.isclose(float(value.text),old_val,abs_tol=1e-12,rel_tol=1e-12):
        raise ValueError(f"Workbook and cached chart differ at {sheet_name}!{a1_coord}. Check source data first.")
    value.text=str(new_val)
    parts[name]=etree.tostring(sheet,encoding="utf-8",xml_declaration=True,standalone=True)
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,"w",zipfile.ZIP_DEFLATED) as dst:
        for part,buf in parts.items():
            dst.writestr(part,buf)
    with zipfile.ZipFile(io.BytesIO(stream.getvalue())) as check:
        return stream.getvalue(),float(locate(check.read(name))[1].text)


def _resolve_formula_point_a1(formula_str, point_idx, fallback_col_idx=None, fallback_row_start=2):
    from source_ingestor import col_idx_to_letters
    name,sep,rng=(formula_str or "").strip().lstrip("=").rpartition("!")
    name=name.strip()
    if not sep or not name or "[" in name or "]" in name:
        raise ValueError("A concrete embedded series range is required.")
    if name.startswith("'") and name.endswith("'"):
        name=name[1:-1].replace("''","'")
    coords=rng.replace("$","").strip().upper().split(":")
    if not 1<=len(coords)<=2 or any(not re.fullmatch(r"[A-Z]{1,3}[1-9]\d*",c) for c in coords):
        raise ValueError("Only single-area chart series can be edited by point.")
    r0,c0=parse_a1_coord(coords[0])
    r1,c1=parse_a1_coord(coords[-1])
    if (r1!=r0 and c1!=c0) or r1<r0 or c1<c0 or not 0<=point_idx<=max(r1-r0,c1-c0):
        raise ValueError("Point is outside the specified row or column range.")
    return name,f"{col_idx_to_letters(c0+(point_idx if c1>c0 else 0))}{r0+(point_idx if r1>r0 else 0)}"


def _apply_native_chart_updates(slide, chart_ops, default_shape_id=None, step_no=1):
    """Keep each batch atomic even if a later selector fails after an earlier edit."""
    copies=[]
    for _,_,shape in _iter_shapes_with_containers(slide.shapes):
        if shape.has_chart:
            part=shape.chart.part
            book=part.chart_workbook.xlsx_part
            copies.append(([(v,v.text) for v in part._element.iter(f"{NS_C}v")],book,book.blob if book is not None else None))
    try:
        return _edit_chart_points(slide,chart_ops,default_shape_id,step_no)
    except Exception:
        for vals,book,data in copies:
            for v,text in vals:
                v.text=text
            if book is not None:
                book._blob=data
        raise


def _edit_chart_points(slide: Any, chart_ops: list[dict[str, Any]], default_shape_id: int | None = None, step_no: int = 1) -> list[dict[str, Any]]:
    """Update native OOXML chart XML cache AND embedded `.xlsx` workbook, asserting agreement on reopen."""
    chart_shapes = [s for _, _, s in _iter_shapes_with_containers(slide.shapes) if getattr(s, "has_chart", False)]
    if not chart_shapes:
        raise ValueError(f"Step {step_no}: chart update requested on slide with zero native charts.")

    logs: list[dict[str, Any]] = []
    import math
    touched=set()
    for c_op in chart_ops:
        req_sid = c_op.get("target_shape_id") or c_op.get("chart_shape_id") or default_shape_id
        if req_sid is not None:
            c_shp = next((s for s in chart_shapes if s.shape_id == int(req_sid)), None)
            if c_shp is None:
                raise ValueError(f"Step {step_no}: chart target_shape_id={req_sid} not found on slide.")
        elif len(chart_shapes) == 1:
            c_shp = chart_shapes[0]
        else:
            raise ValueError(f"Step {step_no}: slide has {len(chart_shapes)} charts {[s.shape_id for s in chart_shapes]}; specify target_shape_id.")

        chart_part = c_shp.chart.part
        c_root = chart_part._element
        plot_area = c_root.find(f".//{NS_C}plotArea")
        if plot_area is None:
            raise ValueError(f"Step {step_no}: chart shape_id={c_shp.shape_id} missing <c:plotArea>.")

        chart_type_els = [ch for ch in plot_area if (ch.tag.split("}")[-1] if "}" in ch.tag else ch.tag).endswith("Chart")]
        if not chart_type_els:
            raise ValueError(f"Step {step_no}: no chart plot element found inside <c:plotArea>.")
        ct_tags = {ch.tag.split("}")[-1] for ch in chart_type_els}
        unsupported = ct_tags - SUPPORTED_CHART_TAGS
        if unsupported:
            raise ValueError(f"Step {step_no}: unsupported native chart type(s) {sorted(unsupported)}; supported: {sorted(SUPPORTED_CHART_TAGS)}.")

        all_ser_els = []
        for cte in chart_type_els:
            all_ser_els.extend(cte.findall(f"{NS_C}ser"))
        if not all_ser_els:
            raise ValueError(f"Step {step_no}: chart shape_id={c_shp.shape_id} has zero <c:ser> series.")

        # Resolve target series by `series_index` or `series` name
        ser_idx: int | None = None
        if c_op.get("series_index") is not None:
            ser_idx = int(c_op["series_index"])
            if not (0 <= ser_idx < len(all_ser_els)):
                raise ValueError(f"Step {step_no}: series_index={ser_idx} out of range (0..{len(all_ser_els) - 1}).")
        elif c_op.get("series") is not None:
            target_sname = str(c_op["series"]).strip()
            for idx_s, s_el in enumerate(all_ser_els):
                tx_v = s_el.xpath(".//*[local-name()='tx']//*[local-name()='v']/text()")
                sname = str(tx_v[0]).strip() if tx_v else ""
                if sname == target_sname:
                    ser_idx = idx_s
                    break
            if ser_idx is None:
                raise ValueError(f"Step {step_no}: series {target_sname!r} not found in chart shape_id={c_shp.shape_id}.")
        elif len(all_ser_els) == 1:
            ser_idx = 0
        else:
            raise ValueError(f"Step {step_no}: chart has {len(all_ser_els)} series; specify 'series' or 'series_index'.")

        ser_el = all_ser_els[ser_idx]

        if c_op.get("series") is not None:
            target=str(c_op["series"]).strip()
            def named(el):
                vals=el.xpath(".//*[local-name()='tx']//*[local-name()='v']/text()")
                return bool(vals and str(vals[0]).strip()==target)
            matches=[n for n,el in enumerate(all_ser_els) if named(el)]
            if ser_idx not in matches or (len(matches)!=1 and c_op.get("series_index") is None):
                raise ValueError(f"Step {step_no}: check series name and index. Candidates: {matches}.")
        # Resolve point index by `point_index` or `category` label
        pt_idx: int | None = None
        if c_op.get("point_index") is not None:
            pt_idx = int(c_op["point_index"])
        elif c_op.get("category") is not None:
            target_cat = str(c_op["category"]).strip()
            cat_el = ser_el.find(f"{NS_C}cat")
            if cat_el is not None:
                for pt_el in cat_el.xpath(".//*[local-name()='pt']"):
                    v_nodes = pt_el.xpath("./*[local-name()='v']/text()")
                    if v_nodes and str(v_nodes[0]).strip() == target_cat:
                        pt_idx = int(pt_el.get("idx", "0"))
                        break
            if pt_idx is None:
                raise ValueError(f"Step {step_no}: category {target_cat!r} not found in series {ser_idx}.")
        else:
            raise ValueError(f"Step {step_no}: chart update requires 'category' or 'point_index'.")

        if c_op.get("category") is not None:
            target=str(c_op["category"]).strip()
            cat_el=ser_el.find(f"{NS_C}cat")
            labels=cat_el.xpath(".//*[local-name()='pt']") if cat_el is not None else []
            hits=[int(el.get("idx","-1")) for el in labels if str(el.findtext(f"{NS_C}v","")).strip()==target]
            if pt_idx not in hits or (len(hits)!=1 and c_op.get("point_index") is None):
                raise ValueError(f"Step {step_no}: check category and point index. Candidates: {hits}.")
        address=(c_shp.shape_id,ser_idx,pt_idx)
        if address in touched:
            raise ValueError(f"Step {step_no}: duplicate chart point {address}.")
        touched.add(address)
        val_container = ser_el.find(f"{NS_C}val")
        if val_container is None:
            val_container = ser_el.find(f"{NS_C}yVal")
        if val_container is None:
            raise ValueError(f"Step {step_no}: series {ser_idx} has neither <c:val> nor <c:yVal>.")

        num_cache = val_container.find(f".//{NS_C}numCache")
        if num_cache is None:
            num_cache = val_container.find(f".//{NS_C}numLit")
        if num_cache is None:
            raise ValueError(f"Step {step_no}: series {ser_idx} missing <c:numCache>.")

        target_pt_el = next(
            (pt for pt in num_cache.findall(f"{NS_C}pt") if int(pt.get("idx", "-1")) == pt_idx),
            None,
        )
        if target_pt_el is None:
            raise ValueError(f"Step {step_no}: point_index={pt_idx} not found in series {ser_idx} <c:numCache>.")

        v_el = target_pt_el.find(f"{NS_C}v")
        if v_el is None or v_el.text is None:
            raise ValueError(f"Step {step_no}: point_index={pt_idx} in series {ser_idx} has empty <c:v>.")

        old_val = float(v_el.text.strip())
        if c_op.get("expected_old_value") is not None:
            exp_old = float(c_op["expected_old_value"])
            if not math.isfinite(exp_old) or not math.isclose(old_val,exp_old,rel_tol=1e-12,abs_tol=1e-12):
                raise ValueError(
                    f"Step {step_no}: chart value mismatch at series={ser_idx}, point={pt_idx}: expected old={exp_old}, actual={old_val}."
                )

        new_val = float(c_op["new_value"])
        if not math.isfinite(new_val) or not math.isfinite(old_val) or isinstance(c_op["new_value"],bool):
            raise ValueError("A chart value must be a finite number.")
        v_el.text = str(int(new_val)) if (new_val.is_integer() and "." not in str(c_op["new_value"])) else str(new_val)

        # Synchronize embedded `.xlsx` workbook if present!
        wb_verified = False
        wb_cell_a1 = None
        cw = getattr(chart_part, "chart_workbook", None)
        xlsx_part = getattr(cw, "xlsx_part", None) if cw is not None else None
        if xlsx_part is not None:
            f_el = val_container.find(f".//{NS_C}f")
            formula_txt = f_el.text.strip() if (f_el is not None and f_el.text) else ""
            sh_name, cell_a1 = _resolve_formula_point_a1(formula_txt, pt_idx, fallback_col_idx=ser_idx + 1, fallback_row_start=2)
            updated_blob, read_back = _update_xlsx_blob_numeric_cell(xlsx_part.blob, sh_name, cell_a1, new_val, old_val)
            if abs(read_back - new_val) > 1e-6:
                raise RuntimeError(f"Step {step_no}: embedded chart workbook verification failed ({read_back} != {new_val}).")
            xlsx_part._blob = updated_blob
            wb_verified = True
            wb_cell_a1 = f"{sh_name or 'Sheet1'}!{cell_a1}"

        # Re-read cache from XML to confirm cache == workbook
        reread_cache = float(target_pt_el.find(f"{NS_C}v").text.strip())
        if abs(reread_cache - new_val) > 1e-6:
            raise RuntimeError(f"Step {step_no}: chart XML cache verification failed ({reread_cache} != {new_val}).")

        logs.append({
            "chart_shape_id": c_shp.shape_id,
            "series_index": ser_idx,
            "point_index": pt_idx,
            "old_value": old_val,
            "new_value": new_val,
            "workbook_synced": wb_verified,
            "matched_series":c_op.get("series"), "matched_category":c_op.get("category"),
            "workbook_cell": wb_cell_a1,
        })
    return logs


def _validate_figure_asset_path(fig_spec: dict[str, Any], base_dir: Path) -> tuple[Path | None, str | None]:
    img_rel = fig_spec.get("image_path") or fig_spec.get("output_path") or fig_spec.get("path")
    if not img_rel:
        return None, f"Figure spec missing image_path for '{fig_spec.get('figure_id', 'unknown')}'"
    p = Path(str(img_rel))
    img_path = p if p.is_absolute() else (base_dir / p).resolve()
    if not img_path.is_file():
        return None, f"Figure file not found for '{fig_spec.get('figure_id', 'unknown')}': {img_path}"
    try:
        with Image.open(img_path) as im:
            im.verify()
    except Exception as exc:
        return None, f"Invalid image file '{img_path}': {exc}"
    return img_path, None


def _is_corner_logo(shp: Any, w_pt: float, h_pt: float) -> bool:
    sw = emu_to_pt(shp.width)
    sh = emu_to_pt(shp.height)
    st = emu_to_pt(shp.top)
    return (sw < w_pt * 0.14 and sh < h_pt * 0.14) and (st < h_pt * 0.14 or (st + sh) > h_pt * 0.86)


def _is_eligible_visual_target(shp: Any, allow_table: bool = False) -> bool:
    if shp.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(shp, "image"):
        return True
    if shp.is_placeholder and any(k in str(shp.placeholder_format.type) for k in VISUAL_ONLY_TOKENS + ("OBJECT",)):
        return True
    if allow_table and shp.has_table:
        return True
    return False


def _apply_replace_or_insert_figure(
    prs: Presentation,
    slide: Any,
    op: dict[str, Any],
    base_dir: Path,
    replace_existing: bool = True,
    step_no: int = 1,
    slide_number: int = 1,
) -> dict[str, Any]:
    """Validate replacement image FIRST, then replace targeted visual in-place (preserving z-order/group/crop/rotation) or insert."""
    w_pt = emu_to_pt(prs.slide_width)
    h_pt = emu_to_pt(prs.slide_height)
    fig_spec = op.get("figure") if isinstance(op.get("figure"), dict) else op

    img_path, asset_err = _validate_figure_asset_path(fig_spec, base_dir)
    if asset_err or img_path is None:
        return {"missing_figure_error": asset_err, "fit_errors": []}

    all_pic_entries = [
        (cont, grp, shp)
        for cont, grp, shp in _iter_shapes_with_containers(slide.shapes)
        if (shp.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(shp, "image"))
    ]
    content_pic_entries = [
        (cont, grp, shp)
        for cont, grp, shp in all_pic_entries
        if grp is not None or not _is_corner_logo(shp, w_pt, h_pt)
    ]
    allow_tbl = bool(op.get("allow_replace_table") or op.get("replace_table"))

    target_entry: tuple[Any, Any, Any] | None = None
    if replace_existing:
        if op.get("target_shape_id") is not None:
            tsid = int(op["target_shape_id"])
            hit = next(
                ((cont, grp, shp) for cont, grp, shp in _iter_shapes_with_containers(slide.shapes) if shp.shape_id == tsid),
                None,
            )
            if hit is None:
                raise ValueError(f"Step {step_no}: target_shape_id={tsid} not found on slide.")
            if not _is_eligible_visual_target(hit[2], allow_table=allow_tbl):
                raise ValueError(
                    f"Step {step_no}: target_shape_id={tsid} has disallowed type {hit[2].shape_type} (native tables/text/charts require explicit handling)."
                )
            target_entry = hit
        elif "picture_index" in op:
            pic_idx = int(op["picture_index"])
            pool = all_pic_entries if op.get("include_decorative_logos") else content_pic_entries
            if not (0 <= pic_idx < len(pool)):
                raise ValueError(
                    f"Step {step_no}: picture_index={pic_idx} out of range for slide with {len(pool)} eligible picture(s)."
                )
            target_entry = pool[pic_idx]
        else:
            if len(content_pic_entries) > 1:
                raise ValueError(
                    f"Step {step_no}: ambiguous replace_figure on slide with {len(content_pic_entries)} content pictures "
                    f"{[s.shape_id for _, _, s in content_pic_entries]}; specify target_shape_id or picture_index."
                )
            if len(content_pic_entries) == 1:
                target_entry = content_pic_entries[0]
            elif allow_tbl:
                tbl_hits = [(cont, grp, s) for cont, grp, s in _iter_shapes_with_containers(slide.shapes) if s.has_table]
                if len(tbl_hits) == 1:
                    target_entry = tbl_hits[0]
                else:
                    raise ValueError(f"Step {step_no}: replace_table ambiguous or no table present (count={len(tbl_hits)}).")
            else:
                raise ValueError(
                    f"Step {step_no}: replace_figure found zero content pictures on slide (native tables are protected); use insert_figure or specify target_shape_id."
                )

    # Remove caption ONLY when explicitly declared via `caption_shape_id`
    if op.get("caption_shape_id") is not None:
        cap_sid = int(op["caption_shape_id"])
        cap_hit = next(
            (shp for _, _, shp in _iter_shapes_with_containers(slide.shapes) if shp.shape_id == cap_sid),
            None,
        )
        if cap_hit is None:
            raise ValueError(f"Step {step_no}: caption_shape_id={cap_sid} not found on slide.")
        cap_hit._element.getparent().remove(cap_hit._element)

    if target_entry is not None:
        parent_shapes, parent_group, old_vis = target_entry
        old_el = old_vis._element
        parent_el = old_el.getparent()
        old_z_index = list(parent_el).index(old_el)

        box_left = emu_to_pt(old_vis.left)
        box_top = emu_to_pt(old_vis.top)
        box_w = emu_to_pt(old_vis.width)
        box_h = emu_to_pt(old_vis.height)
        old_rot = float(getattr(old_vis, "rotation", 0.0) or 0.0)
        old_crops = (
            float(getattr(old_vis, "crop_left", 0.0) or 0.0),
            float(getattr(old_vis, "crop_top", 0.0) or 0.0),
            float(getattr(old_vis, "crop_right", 0.0) or 0.0),
            float(getattr(old_vis, "crop_bottom", 0.0) or 0.0),
        )
        has_old_crop = any(c > 0.001 for c in old_crops) and not bool(op.get("reset_crop", False))
        preserve_rot = (abs(old_rot) > 0.01) and not bool(op.get("reset_rotation", False))

        # Group-child or cropped/rotated in-place replacement: add inside the same container & preserve z-order!
        if parent_group is not None or has_old_crop or preserve_rot:
            with Image.open(img_path) as im:
                nat_w, nat_h = im.size
            eff_nw = nat_w * max(0.05, 1.0 - old_crops[0] - old_crops[2]) if has_old_crop else float(nat_w)
            eff_nh = nat_h * max(0.05, 1.0 - old_crops[1] - old_crops[3]) if has_old_crop else float(nat_h)
            img_ar = eff_nw / max(1.0, eff_nh)
            if img_ar >= box_w / max(1.0, box_h):
                pw, ph = box_w, box_w / img_ar
            else:
                ph, pw = box_h, box_h * img_ar
            pl = box_left + (box_w - pw) / 2.0
            pt = box_top + (box_h - ph) / 2.0

            new_pic = parent_shapes.add_picture(
                str(img_path),
                pt_to_emu(pl),
                pt_to_emu(pt),
                width=pt_to_emu(pw),
                height=pt_to_emu(ph),
            )
            if has_old_crop:
                new_pic.crop_left, new_pic.crop_top, new_pic.crop_right, new_pic.crop_bottom = old_crops
            if preserve_rot:
                new_pic.rotation = old_rot

            # Move `new_pic._element` to exact `old_z_index` and remove `old_el`
            parent_el.remove(new_pic._element)
            parent_el.insert(old_z_index, new_pic._element)
            parent_el.remove(old_el)
            return {
                "shape_id": new_pic.shape_id,
                "image_path": str(img_path),
                "preserved_group": parent_group is not None,
                "preserved_rotation_deg": old_rot if preserve_rot else 0.0,
                "fit_errors": [],
            }

        parent_el.remove(old_el)
        box_h = min(box_h, h_pt * 0.90 - box_top)
        res = place_aspect_locked_figure(
            slide, fig_spec, box_left, box_top, box_w, box_h, base_dir, allow_missing_placeholder=False, slide_number=slide_number
        )
        # Restore original z-order for top-level ungrouped picture
        placed_shp = next((s for s in slide.shapes if s.shape_id == res.get("shape_id")), None)
        if placed_shp is not None and placed_shp._element.getparent() is parent_el:
            parent_el.remove(placed_shp._element)
            parent_el.insert(min(old_z_index, len(parent_el)), placed_shp._element)
        return res

    # `insert_figure` path: partition wide body placeholder if needed without touching existing tables
    body_shp = _find_primary_body_shape(slide)
    if body_shp is not None and emu_to_pt(body_shp.width) > w_pt * 0.58:
        orig_left = emu_to_pt(body_shp.left)
        new_left_w = w_pt * 0.90 * 0.44
        body_shp.width = pt_to_emu(new_left_w)
        box_left = orig_left + new_left_w + (w_pt * 0.90 * 0.04)
        box_top = max(h_pt * 0.20, emu_to_pt(body_shp.top))
        box_w = w_pt * 0.95 - box_left
        box_h = min(h_pt * 0.68, emu_to_pt(body_shp.height))
    else:
        box_left = w_pt * 0.48
        box_top = h_pt * 0.20
        box_w = w_pt * 0.47
        box_h = h_pt * 0.68
    return place_aspect_locked_figure(
        slide, fig_spec, box_left, box_top, box_w, box_h, base_dir, allow_missing_placeholder=False, slide_number=slide_number
    )


def _apply_update_slide(
    prs: Presentation,
    slide: Any,
    op: dict[str, Any],
    base_dir: Path,
    step_no: int = 1,
    slide_number: int = 1,
) -> dict[str, Any]:
    w_pt = emu_to_pt(prs.slide_width)
    h_pt = emu_to_pt(prs.slide_height)
    result_info: dict[str, Any] = {
        "replacements_made": 0,
        "chart_updates_applied": [],
        "missing_figure_error": None,
        "fit_errors": [],
    }

    # 1. Segment-boundary-safe single-pass `text_replacements` with expected match verification
    replacements = op.get("text_replacements")
    if isinstance(replacements, dict) and replacements:
        target_sid = int(op["target_shape_id"]) if op.get("target_shape_id") is not None else None
        per_key_counts: dict[str, int] = {str(k): 0 for k in replacements if str(k)}
        matched_target_shape = False
        total_hits = 0

        for shp in _iter_leaf_shapes(slide.shapes):
            if target_sid is not None and shp.shape_id != target_sid:
                continue
            matched_target_shape = True
            if shp.has_text_frame:
                for para in shp.text_frame.paragraphs:
                    total_hits += _apply_single_pass_replacements_to_paragraph(
                        para, shp.text_frame, replacements, per_key_counts=per_key_counts
                    )
            if shp.has_table:
                for row in shp.table.rows:
                    for cell in row.cells:
                        if getattr(cell, "is_spanned", False):
                            continue
                        for para in cell.text_frame.paragraphs:
                            total_hits += _apply_single_pass_replacements_to_paragraph(
                                para, cell.text_frame, replacements, per_key_counts=per_key_counts
                            )

        if target_sid is not None and not matched_target_shape:
            raise ValueError(f"Step {step_no}: target_shape_id={target_sid} not found on slide.")

        allow_zero = bool(op.get("allow_zero_matches", False))
        exp_counts = op.get("expected_match_counts") or op.get("expected_replacements")
        if isinstance(exp_counts, int):
            if total_hits != exp_counts:
                raise ValueError(
                    f"Step {step_no}: text_replacements made {total_hits} total replacements, expected {exp_counts} (per_key={per_key_counts})."
                )
        elif isinstance(exp_counts, dict):
            for ek, ev in exp_counts.items():
                actual_k = per_key_counts.get(str(ek), 0)
                if actual_k != int(ev):
                    raise ValueError(
                        f"Step {step_no}: text_replacements key {ek!r} matched {actual_k} times, expected {int(ev)}."
                    )
        elif not allow_zero:
            zero_keys = [k for k, cnt in per_key_counts.items() if cnt == 0]
            if zero_keys:
                raise ValueError(
                    f"Step {step_no}: text_replacements key(s) {zero_keys} matched 0 times on slide {slide_number} (set allow_zero_matches=true if optional)."
                )

        result_info["replacements_made"] = total_hits
        result_info["per_key_replacements"] = per_key_counts

    # 2. Update Title if provided (supports explicit `title_shape_id` or `target_shape_id` when title-only)
    if op.get("title") is not None:
        new_title = str(op["title"]).strip()
        title_sid = op.get("title_shape_id") or (
            op.get("target_shape_id")
            if (op.get("bullets") is None and not op.get("text_replacements") and not op.get("figure") and not op.get("chart_updates"))
            else None
        )
        t_shp = None
        if title_sid is not None:
            t_shp = next((s for s in _iter_leaf_shapes(slide.shapes) if s.shape_id == int(title_sid)), None)
            if t_shp is None or not t_shp.has_text_frame:
                raise ValueError(f"Step {step_no}: title_shape_id={title_sid} not found or lacks text_frame.")
        else:
            t_shp = slide.shapes.title
            if t_shp is None:
                for shp in slide.shapes:
                    if shp.has_text_frame and emu_to_pt(shp.top) < h_pt * 0.18:
                        t_shp = shp
                        break
        if t_shp is None:
            t_shp = slide.shapes.add_textbox(
                pt_to_emu(w_pt * 0.05),
                pt_to_emu(h_pt * 0.04),
                pt_to_emu(w_pt * 0.90),
                pt_to_emu(h_pt * 0.13),
            )
        if op.get("expected_old_title") is not None:
            cur_t = t_shp.text_frame.text.strip()
            if cur_t != str(op["expected_old_title"]).strip():
                raise ValueError(f"Step {step_no}: expected_old_title={op['expected_old_title']!r}, got {cur_t!r}.")
        rpr = _clone_first_rpr(t_shp.text_frame)
        _clear_extra_paragraphs(t_shp.text_frame)
        fit_t_pt, t_ok, t_ex = choose_fitting_font_pt(
            [new_title],
            emu_to_pt(t_shp.width),
            emu_to_pt(t_shp.height),
            preferred_pt=24.0,
            floor_pt=MIN_TITLE_PT,
            line_spacing=1.22,
            para_gap_pt=0,
        )
        if not t_ok and new_title:
            result_info["fit_errors"].append({
                "slide": slide_number,
                "element": "title",
                "floor_pt": MIN_TITLE_PT,
                "excess_height_pt": t_ex,
                "detail": f"Slide {slide_number} updated title overflows box by {t_ex:.1f}pt at {MIN_TITLE_PT}pt floor.",
            })
        _write_runs_preserving_rpr(t_shp.text_frame.paragraphs[0], new_title, rpr, override_font_pt=fit_t_pt)

    # 3. Update Bullets if provided (unifying `body_shape_id` and `target_shape_id`)
    if op.get("bullets") is not None:
        bullets_raw = list(op["bullets"])
        eff_body_sid = op.get("body_shape_id")
        if eff_body_sid is None and op.get("target_shape_id") is not None and not op.get("text_replacements") and not op.get("figure"):
            eff_body_sid = op.get("target_shape_id")
        body_shp = _find_primary_body_shape(
            slide,
            target_shape_id=eff_body_sid,
            target_ph_idx=op.get("body_placeholder_idx"),
        )
        if body_shp is None and bullets_raw:
            body_shp = slide.shapes.add_textbox(
                pt_to_emu(w_pt * 0.05),
                pt_to_emu(h_pt * 0.20),
                pt_to_emu(w_pt * 0.90),
                pt_to_emu(h_pt * 0.68),
            )
        if body_shp is not None:
            if (op.get("figure") or op.get("table")) and emu_to_pt(body_shp.width) > w_pt * 0.62:
                body_shp.width = pt_to_emu(w_pt * 0.90 * 0.44)

            btf = body_shp.text_frame
            btf.word_wrap = True
            rpr = _clone_first_rpr(btf)
            _clear_extra_paragraphs(btf)

            if not bullets_raw:
                _write_runs_preserving_rpr(btf.paragraphs[0], "", rpr)
            else:
                parsed_b: list[tuple[str, int]] = []
                for b_item in bullets_raw:
                    if isinstance(b_item, dict):
                        b_txt = str(b_item.get("text", "")).strip()
                        b_lvl = max(0, min(int(b_item.get("level", 0)), 2))
                    else:
                        raw_b = str(b_item)
                        b_lvl = 1 if raw_b.startswith(("  -", "  *", "↳", "\t")) else 0
                        b_txt = re.sub(r"^\s*(?:[-•↳]|\*(?!\*))\s*", "", raw_b).strip()
                    if b_txt:
                        parsed_b.append((b_txt, b_lvl))

                fit_b_pt, b_ok, b_ex = choose_fitting_font_pt(
                    [t for t, _ in parsed_b],
                    emu_to_pt(body_shp.width),
                    emu_to_pt(body_shp.height),
                    preferred_pt=17.0,
                    floor_pt=MIN_BODY_PT,
                    levels=[lv for _, lv in parsed_b],
                )
                if not b_ok and parsed_b:
                    result_info["fit_errors"].append({
                        "slide": slide_number,
                        "element": "body_text",
                        "shape_id": body_shp.shape_id,
                        "floor_pt": MIN_BODY_PT,
                        "excess_height_pt": b_ex,
                        "detail": f"Slide {slide_number} updated bullets overflow box by {b_ex:.1f}pt at {MIN_BODY_PT}pt floor.",
                    })
                for idx, (b_txt, b_lvl) in enumerate(parsed_b):
                    p = btf.paragraphs[0] if idx == 0 else btf.add_paragraph()
                    p.level = b_lvl
                    p.space_after = Pt(6 if p.level == 0 else 4)
                    p.line_spacing = 1.25
                    lvl_pt = max(MIN_SUBBODY_PT, fit_b_pt - 1.5 * p.level)
                    disp = b_txt if body_shp.is_placeholder else (b_txt if b_txt.startswith("•") else f"•  {b_txt}")
                    _write_runs_preserving_rpr(p, disp, rpr, override_font_pt=lvl_pt)

    # 4. Update Table cells with bounds checking, merge-origin conflict rejection & measured cell fit
    if isinstance(op.get("table_updates"), list) and op["table_updates"]:
        tbl_shapes = [s for s in _iter_leaf_shapes(slide.shapes) if s.has_table]
        if not tbl_shapes:
            raise ValueError(f"Step {step_no}: table_updates requested on slide with zero tables.")
        eff_tbl_sid = op.get("table_shape_id") or (
            op.get("target_shape_id") if not op.get("text_replacements") and not op.get("figure") else None
        )
        if eff_tbl_sid is not None:
            target_tbl_shp = next((s for s in tbl_shapes if s.shape_id == int(eff_tbl_sid)), None)
            if target_tbl_shp is None:
                raise ValueError(f"Step {step_no}: table_shape_id={eff_tbl_sid} not found on slide.")
        else:
            t_idx = int(op.get("table_index", 0))
            if not (0 <= t_idx < len(tbl_shapes)):
                raise ValueError(f"Step {step_no}: table_index={t_idx} out of range (0..{len(tbl_shapes) - 1}).")
            target_tbl_shp = tbl_shapes[t_idx]

        tbl = target_tbl_shp.table
        touched_origins: dict[tuple[int, int], tuple[int, int]] = {}
        for cell_op in op["table_updates"]:
            r_i = int(cell_op["row"])
            c_i = int(cell_op["col"])
            orig_r, orig_c, cell = _resolve_merge_origin_coords(tbl, r_i, c_i)
            if (orig_r, orig_c) in touched_origins:
                prev_req = touched_origins[(orig_r, orig_c)]
                raise ValueError(
                    f"Step {step_no}: conflicting table_updates in same operation both resolve to merged cell origin "
                    f"({orig_r}, {orig_c}) via {prev_req} and ({r_i}, {c_i})."
                )
            touched_origins[(orig_r, orig_c)] = (r_i, c_i)

            if cell_op.get("expected_old_value") is not None:
                cur_c_txt = cell.text.strip()
                if cur_c_txt != str(cell_op["expected_old_value"]).strip():
                    raise ValueError(
                        f"Step {step_no}: table cell ({r_i},{c_i}) expected old value {cell_op['expected_old_value']!r}, got {cur_c_txt!r}."
                    )

            new_val = str(cell_op["value"])
            rpr = _clone_first_rpr(cell.text_frame)
            _clear_extra_paragraphs(cell.text_frame)
            _write_runs_preserving_rpr(cell.text_frame.paragraphs[0], new_val, rpr)

        result_info["fit_errors"].extend(
            measure_native_table_fit(target_tbl_shp, slide_number=slide_number, floor_pt=MIN_TABLE_PT)
        )

    # 5. Native Chart Data Updates if requested inside `update_slide`
    if isinstance(op.get("chart_updates"), list) and op["chart_updates"]:
        result_info["chart_updates_applied"] = _apply_native_chart_updates(
            slide, op["chart_updates"], default_shape_id=op.get("target_shape_id"), step_no=step_no
        )

    # 6. Optional Figure or Table insertion/replacement inside `update_slide`
    if isinstance(op.get("figure"), dict):
        sub_op: dict[str, Any] = {"figure": op["figure"]}
        for k_fwd in ("picture_index", "target_shape_id", "caption_shape_id", "allow_replace_table", "reset_crop", "reset_rotation"):
            if k_fwd in op:
                sub_op[k_fwd] = op[k_fwd]
        has_any_pic = any(
            (s.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(s, "image"))
            for _, _, s in _iter_shapes_with_containers(slide.shapes)
        )
        fig_res = _apply_replace_or_insert_figure(
            prs, slide, sub_op, base_dir, replace_existing=has_any_pic, step_no=step_no, slide_number=slide_number
        )
        if isinstance(fig_res, dict):
            if fig_res.get("missing_figure_error"):
                result_info["missing_figure_error"] = fig_res["missing_figure_error"]
            result_info["fit_errors"].extend(fig_res.get("fit_errors", []))

    if isinstance(op.get("table"), dict):
        vx = w_pt * 0.49
        vy = h_pt * 0.21
        vw = w_pt * 0.46
        vh = h_pt * 0.66
        t_res = place_academic_table(slide, op["table"], vx, vy, vw, vh, slide_number=slide_number)
        result_info["fit_errors"].extend(t_res.get("fit_errors", []))

    # 7. Update Speaker Notes if provided
    if op.get("speaker_notes") is not None:
        notes_txt = str(op["speaker_notes"]).strip()
        write_speaker_notes_safe(slide, notes_txt)

    return result_info


def _remap_xml_rids(xml_root: Any, rid_map: dict[str, str]) -> None:
    """Simultaneously remap all `r:*` relationship ID attributes in `xml_root` without double-substitution."""
    if not rid_map or all(k == v for k, v in rid_map.items()):
        return
    for el in xml_root.iter():
        for attr_k, attr_v in list(el.attrib.items()):
            if attr_k.startswith(NS_R) and attr_v in rid_map:
                el.attrib[attr_k] = rid_map[attr_v]


def _allocate_unique_packuri(src_partname: str, used_uris: set[str]) -> PackURI:
    low = src_partname.lower()
    if low not in used_uris:
        used_uris.add(low)
        return PackURI(src_partname)
    m = re.match(r"^(.*?)(\d*)(\.[^./]+)$", src_partname)
    if m:
        prefix, num_s, ext = m.group(1), m.group(2), m.group(3)
        idx = int(num_s) + 1 if num_s else 1
    else:
        prefix, idx, ext = src_partname + "_", 1, ""
    while True:
        cand = f"{prefix}{idx}{ext}"
        if cand.lower() not in used_uris:
            used_uris.add(cand.lower())
            return PackURI(cand)
        idx += 1


def _clone_opc_part_recursive(
    src_part: Any,
    dst_pkg: Any,
    part_memo: dict[str, Any],
    slide_part_map: dict[str, Any],
    used_uris: set[str],
) -> Any:
    """Recursively clone an internal OPC part (images, charts+workbooks, SmartArt diagrams, media) into `dst_pkg`."""
    src_key = str(src_part.partname)
    if src_key in slide_part_map:
        return slide_part_map[src_key]
    if src_key in part_memo:
        return part_memo[src_key]

    low_pn = src_key.lower()
    if "vbaproject" in low_pn or "/activex/" in low_pn:
        raise RuntimeError(f"Unsupported macro/ActiveX binary dependency during template rebind: {src_key}")

    new_uri = _allocate_unique_packuri(src_key, used_uris)
    src_blob = src_part.blob
    dst_part = PartFactory(new_uri, src_part.content_type, dst_pkg, src_blob)
    part_memo[src_key] = dst_part

    def _rid_sort_key(rel_item: Any) -> tuple[int, str]:
        rid = str(rel_item.rId)
        return (0, f"{int(rid[3:]):06d}") if (rid.startswith("rId") and rid[3:].isdigit()) else (1, rid)

    rid_map: dict[str, str] = {}
    for rel in sorted(src_part.rels.values(), key=_rid_sort_key):
        if rel.is_external:
            new_rid = dst_part.relate_to(rel.target_ref, rel.reltype, is_external=True)
            rid_map[rel.rId] = new_rid
        else:
            if any(skip in rel.reltype for skip in ("slideLayout", "slideMaster", "notesMaster", "theme")):
                continue
            child_dst = _clone_opc_part_recursive(rel.target_part, dst_pkg, part_memo, slide_part_map, used_uris)
            new_rid = dst_part.relate_to(child_dst, rel.reltype)
            rid_map[rel.rId] = new_rid

    if rid_map and any(k != v for k, v in rid_map.items()) and src_part.content_type.endswith("xml"):
        if hasattr(dst_part, "_element") and dst_part._element is not None:
            _remap_xml_rids(dst_part._element, rid_map)
        else:
            xml_root = etree.fromstring(src_blob)
            _remap_xml_rids(xml_root, rid_map)
            dst_part._blob = etree.tostring(xml_root, xml_declaration=True, encoding="UTF-8", standalone=True)

    return dst_part


def _ph_category(ph_type_attr: str | None) -> str:
    t = (ph_type_attr or "obj").lower()
    if t in {"title", "ctrtitle"}:
        return "title"
    if t == "subTitle".lower():
        return "subtitle"
    if t in {"pic", "clipart", "media"}:
        return "picture"
    if t == "tbl":
        return "table"
    if t == "chart":
        return "chart"
    if t in {"ftr", "sldnum", "dt", "hdr"}:
        return t
    return "body"


def _scale_top_level_sp_tree_geometry(sp_tree: Any, sx: float, sy: float) -> None:
    """Scale top-level `<p:spTree>` child coordinates when target template dimensions differ (aspect-locking pictures & groups)."""
    if abs(sx - 1.0) <= 0.002 and abs(sy - 1.0) <= 0.002:
        return
    s_uni = min(sx, sy)
    for child in sp_tree:
        local = child.tag.split("}")[-1] if "}" in child.tag else child.tag
        if local in {"nvGrpSpPr", "grpSpPr"}:
            continue
        xfrm = None
        if local in {"sp", "pic", "cxnSp"}:
            sp_pr = child.find(f"{NS_P}spPr")
            xfrm = sp_pr.find(f"{NS_A}xfrm") if sp_pr is not None else None
        elif local == "grpSp":
            g_pr = child.find(f"{NS_P}grpSpPr")
            xfrm = g_pr.find(f"{NS_A}xfrm") if g_pr is not None else None
        elif local == "graphicFrame":
            xfrm = child.find(f"{NS_P}xfrm")
        if xfrm is None:
            continue
        off = xfrm.find(f"{NS_A}off")
        ext = xfrm.find(f"{NS_A}ext")
        if off is None or ext is None:
            continue
        ox, oy = int(off.get("x", "0")), int(off.get("y", "0"))
        cx, cy = int(ext.get("cx", "0")), int(ext.get("cy", "0"))
        box_x, box_y = int(round(ox * sx)), int(round(oy * sy))
        box_w, box_h = int(round(cx * sx)), int(round(cy * sy))
        if local in {"pic", "grpSp"} and cx > 0 and cy > 0:
            nw, nh = int(round(cx * s_uni)), int(round(cy * s_uni))
            off.set("x", str(box_x + (box_w - nw) // 2))
            off.set("y", str(box_y + (box_h - nh) // 2))
            ext.set("cx", str(nw))
            ext.set("cy", str(nh))
        else:
            off.set("x", str(box_x))
            off.set("y", str(box_y))
            ext.set("cx", str(box_w))
            ext.set("cy", str(box_h))


def _remap_or_materialize_placeholders(src_slide: Any, cloned_csld: Any, dst_layout: Any) -> None:
    """Bind slide placeholders to compatible `dst_layout` placeholder `idx`s, materializing geometry if target omits a slot."""
    dst_ph_pool: list[tuple[str, str | None, str | None]] = []
    for ph in dst_layout.placeholders:
        ph_el = ph._element.find(f".//{NS_P}ph")
        if ph_el is not None:
            p_type = ph_el.get("type")
            p_idx = ph_el.get("idx")
            dst_ph_pool.append((_ph_category(p_type), p_type, p_idx))

    src_geom_by_sid: dict[int, tuple[int, int, int, int]] = {}
    for shp in src_slide.shapes:
        if all(getattr(shp, attr, None) is not None for attr in ("left", "top", "width", "height")):
            src_geom_by_sid[int(shp.shape_id)] = (int(shp.left), int(shp.top), int(shp.width), int(shp.height))

    used_pool_indices: set[int] = set()
    sp_tree = cloned_csld.find(f"{NS_P}spTree")
    if sp_tree is None:
        return

    for sp in list(sp_tree):
        local = sp.tag.split("}")[-1] if "}" in sp.tag else sp.tag
        if local not in {"sp", "pic", "graphicFrame"}:
            continue
        nv_pr = sp.find(f".//{NS_P}nvPr")
        ph_el = nv_pr.find(f"{NS_P}ph") if nv_pr is not None else None
        if ph_el is None:
            continue

        c_nv_pr = sp.find(f".//{NS_P}cNvPr")
        shp_id = int(c_nv_pr.get("id", "-1")) if c_nv_pr is not None else -1
        cat = _ph_category(ph_el.get("type"))

        match_pool_i = next(
            (i for i, (d_cat, _, _) in enumerate(dst_ph_pool) if i not in used_pool_indices and d_cat == cat),
            None,
        )
        if match_pool_i is None and cat in {"picture", "table", "chart", "body"}:
            match_pool_i = next(
                (i for i, (d_cat, _, _) in enumerate(dst_ph_pool) if i not in used_pool_indices and d_cat == "body"),
                None,
            )

        if match_pool_i is not None:
            used_pool_indices.add(match_pool_i)
            _, d_type, d_idx = dst_ph_pool[match_pool_i]
            if d_type is not None:
                ph_el.set("type", d_type)
            elif "type" in ph_el.attrib:
                del ph_el.attrib["type"]
            if d_idx is not None:
                ph_el.set("idx", d_idx)
            elif "idx" in ph_el.attrib:
                del ph_el.attrib["idx"]
        else:
            # Target layout lacks this placeholder slot! Materialize `<a:xfrm>` from `src_slide` and convert to regular shape
            geom = src_geom_by_sid.get(shp_id)
            if geom is not None and local in {"sp", "pic"}:
                sp_pr = sp.find(f"{NS_P}spPr")
                if sp_pr is None:
                    sp_pr = etree.SubElement(sp, f"{NS_P}spPr")
                xfrm = sp_pr.find(f"{NS_A}xfrm")
                if xfrm is None:
                    xfrm = etree.Element(f"{NS_A}xfrm")
                    sp_pr.insert(0, xfrm)
                if xfrm.find(f"{NS_A}off") is None:
                    etree.SubElement(xfrm, f"{NS_A}off", x=str(geom[0]), y=str(geom[1]))
                if xfrm.find(f"{NS_A}ext") is None:
                    etree.SubElement(xfrm, f"{NS_A}ext", cx=str(geom[2]), cy=str(geom[3]))
                if sp_pr.find(f"{NS_A}prstGeom") is None and local == "sp":
                    pg = etree.SubElement(sp_pr, f"{NS_A}prstGeom", prst="rect")
                    etree.SubElement(pg, f"{NS_A}avLst")
            nv_pr.remove(ph_el)


def opc_transplant_to_template(
    edited_source_pptx: Path,
    template_pptx: Path,
    output_rebound_pptx: Path,
) -> dict[str, Any]:
    """Losslessly transplant slides, native charts/workbooks, SmartArt, groups, links & notes into `template_pptx`."""
    src_prs = Presentation(str(edited_source_pptx))
    dst_prs = Presentation(str(template_pptx))
    clear_all_slides_preserve_masters(dst_prs)

    sx = float(dst_prs.slide_width) / max(1.0, float(src_prs.slide_width))
    sy = float(dst_prs.slide_height) / max(1.0, float(src_prs.slide_height))

    dst_pkg = dst_prs.part.package
    used_uris: set[str] = {str(p.partname).lower() for p in dst_pkg.iter_parts()}
    part_memo: dict[str, Any] = {}
    slide_part_map: dict[str, Any] = {}
    slide_id_map: dict[int, int] = {}
    src_sid_to_dst_rid: dict[int, str] = {}

    # Pass 1: Allocate all target slides bound to matching target template layouts & preserve exact `<p:sldId id>`!
    dst_slides_list: list[Any] = []
    for s_idx, src_slide in enumerate(src_prs.slides, start=1):
        old_sid = int(src_slide.slide_id)
        role = "title" if s_idx == 1 else "content"
        has_vis = any(
            (s.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(s, "image") or s.has_table or getattr(s, "has_chart", False))
            for s in _iter_leaf_shapes(src_slide.shapes)
        )
        req_lay_name = src_slide.slide_layout.name if src_slide.slide_layout else None
        dst_layout = select_slide_layout(dst_prs, req_lay_name, role, has_vis)
        dst_slide = add_slide_collision_safe(dst_prs, dst_layout)
        used_uris.add(str(dst_slide.part.partname).lower())

        # Preserve exact original `slide_id` since `dst_prs` started with empty `_sldIdLst`
        sld_el = dst_prs.slides._sldIdLst[-1]
        sld_el.set("id", str(old_sid))
        slide_id_map[old_sid] = old_sid
        src_sid_to_dst_rid[old_sid] = sld_el.rId
        slide_part_map[str(src_slide.part.partname)] = dst_slide.part
        dst_slides_list.append(dst_slide)

    # Pass 2: Transplant `<p:cSld>`, recursively clone non-layout OPC part graphs, remap `r:*` IDs & transplant notes
    for src_slide, dst_slide in zip(src_prs.slides, dst_slides_list):
        if src_slide._element.get("show") is not None:
            dst_slide._element.set("show", src_slide._element.get("show"))

        # Drop any auto-instantiated relationships on `dst_slide` except `slideLayout`
        for rid, rel in list(dst_slide.part.rels.items()):
            if "slideLayout" not in rel.reltype:
                dst_slide.part.drop_rel(rid)

        rid_map: dict[str, str] = {}
        for rel in src_slide.part.rels.values():
            if "slideLayout" in rel.reltype or "notesSlide" in rel.reltype:
                continue
            if rel.is_external:
                new_rid = dst_slide.part.relate_to(rel.target_ref, rel.reltype, is_external=True)
                rid_map[rel.rId] = new_rid
            else:
                dst_target = _clone_opc_part_recursive(rel.target_part, dst_pkg, part_memo, slide_part_map, used_uris)
                new_rid = dst_slide.part.relate_to(dst_target, rel.reltype)
                rid_map[rel.rId] = new_rid

        src_csld = copy.deepcopy(src_slide._element.find(f"{NS_P}cSld"))
        _remap_xml_rids(src_csld, rid_map)
        _remap_or_materialize_placeholders(src_slide, src_csld, dst_slide.slide_layout)
        sp_tree = src_csld.find(f"{NS_P}spTree")
        if sp_tree is not None:
            _scale_top_level_sp_tree_geometry(sp_tree, sx, sy)

        old_dst_csld = dst_slide._element.find(f"{NS_P}cSld")
        dst_slide._element.replace(old_dst_csld, src_csld)

        # Transplant speaker notes text AND extra non-placeholder graphics/images on `notes_slide`
        if src_slide.has_notes_slide:
            src_ns = src_slide.notes_slide
            dst_ns = dst_slide.notes_slide
            used_uris.add(str(dst_ns.part.partname).lower())

            if src_ns.notes_text_frame is not None and dst_ns.notes_text_frame is not None:
                dst_txbody = dst_ns.notes_text_frame._txBody
                src_txbody = src_ns.notes_text_frame._txBody
                for p_old in list(dst_txbody.findall(f"{NS_A}p")):
                    dst_txbody.remove(p_old)
                ns_text_rid_map: dict[str, str] = {}
                for p_src in src_txbody.findall(f"{NS_A}p"):
                    p_clone = copy.deepcopy(p_src)
                    for el in p_clone.iter():
                        for ak, av in list(el.attrib.items()):
                            if ak.startswith(NS_R) and av in src_ns.part.rels and av not in ns_text_rid_map:
                                nrel = src_ns.part.rels[av]
                                if nrel.is_external:
                                    ns_text_rid_map[av] = dst_ns.part.relate_to(nrel.target_ref, nrel.reltype, is_external=True)
                                else:
                                    ctgt = _clone_opc_part_recursive(nrel.target_part, dst_pkg, part_memo, slide_part_map, used_uris)
                                    ns_text_rid_map[av] = dst_ns.part.relate_to(ctgt, nrel.reltype)
                    _remap_xml_rids(p_clone, ns_text_rid_map)
                    dst_txbody.append(p_clone)
            else:
                notes_txt = extract_notes_text(src_slide)
                if notes_txt:
                    write_speaker_notes_safe(dst_slide, notes_txt)

            # Copy non-placeholder extra graphics/pictures/tables on `notes_slide`
            primary_body_sid = -1
            for ph in src_ns.placeholders:
                if "BODY" in str(ph.placeholder_format.type):
                    primary_body_sid = ph.shape_id
                    break
            max_ns_sid = max([1] + [int(s.shape_id) for s in dst_ns.shapes])
            for n_shp in src_ns.shapes:
                if n_shp.shape_id == primary_body_sid or n_shp.is_placeholder:
                    continue
                n_clone = copy.deepcopy(n_shp._element)
                max_ns_sid += 1
                cnv = n_clone.find(f".//{NS_P}cNvPr")
                if cnv is not None:
                    cnv.set("id", str(max_ns_sid))
                ns_rid_map: dict[str, str] = {}
                for el in n_clone.iter():
                    for ak, av in list(el.attrib.items()):
                        if ak.startswith(NS_R) and av in src_ns.part.rels and av not in ns_rid_map:
                            nrel = src_ns.part.rels[av]
                            if nrel.is_external:
                                ns_rid_map[av] = dst_ns.part.relate_to(nrel.target_ref, nrel.reltype, is_external=True)
                            else:
                                ctgt = _clone_opc_part_recursive(nrel.target_part, dst_pkg, part_memo, slide_part_map, used_uris)
                                ns_rid_map[av] = dst_ns.part.relate_to(ctgt, nrel.reltype)
                _remap_xml_rids(n_clone, ns_rid_map)
                dst_ns.shapes._spTree.append(n_clone)

    # Pass 3: Transplant presentation-level sections (`p14:sectionLst`) and custom shows (`p:custShowLst`)
    src_partname_to_sid = {str(s.part.partname): int(s.slide_id) for s in src_prs.slides}
    src_rid_to_dst_rid: dict[str, str] = {}
    for s_el in src_prs.slides._sldIdLst:
        sid_v = int(s_el.id)
        if sid_v in src_sid_to_dst_rid:
            src_rid_to_dst_rid[s_el.rId] = src_sid_to_dst_rid[sid_v]
    for rid, rel in src_prs.part.rels.items():
        if not rel.is_external and str(rel.target_part.partname) in src_partname_to_sid:
            sid_v = src_partname_to_sid[str(rel.target_part.partname)]
            if sid_v in src_sid_to_dst_rid:
                src_rid_to_dst_rid[rid] = src_sid_to_dst_rid[sid_v]

    src_cust = src_prs._element.find(f"{NS_P}custShowLst")
    if src_cust is not None:
        old_dst_cust = dst_prs._element.find(f"{NS_P}custShowLst")
        if old_dst_cust is not None:
            dst_prs._element.remove(old_dst_cust)
        cloned_cust = copy.deepcopy(src_cust)
        _remap_xml_rids(cloned_cust, src_rid_to_dst_rid)
        dst_prs._element.append(cloned_cust)

    src_ext_lst = src_prs._element.find(f"{NS_P}extLst")
    if src_ext_lst is not None:
        for ext_el in src_ext_lst.findall(f"{NS_P}ext"):
            if any((ch.tag.split("}")[-1] == "sectionLst") for ch in ext_el):
                dst_ext_lst = dst_prs._element.find(f"{NS_P}extLst")
                if dst_ext_lst is None:
                    dst_ext_lst = etree.SubElement(dst_prs._element, f"{NS_P}extLst")
                for old_e in list(dst_ext_lst.findall(f"{NS_P}ext")):
                    if any((ch.tag.split("}")[-1] == "sectionLst") for ch in old_e):
                        dst_ext_lst.remove(old_e)
                dst_ext_lst.append(copy.deepcopy(ext_el))

    _reconcile_slide_reference_graph(dst_prs)

    output_rebound_pptx.parent.mkdir(parents=True, exist_ok=True)
    dst_prs.save(str(output_rebound_pptx))
    verify_pptx_zip_integrity(output_rebound_pptx)
    return {
        "rebound_pptx": str(output_rebound_pptx.resolve()),
        "slide_id_map": slide_id_map,
        "slide_count": len(dst_prs.slides),
        "scale_applied": [round(sx, 4), round(sy, 4)],
        "incomplete_rebinding": False,
    }


def rebind_deck_to_template(
    starting_pptx: Path,
    template_pptx: Path,
    output_rebound_pptx: Path,
) -> dict[str, Any]:
    """Public alias delegating to lossless `opc_transplant_to_template`."""
    return opc_transplant_to_template(starting_pptx, template_pptx, output_rebound_pptx)


def _carry_secondary_objects_onto_primary(prs: Presentation, prim_slide: Any, sec_slide: Any) -> int:
    """Transplant evidence-bearing non-text objects (tables, charts, SmartArt, pictures, groups) onto `prim_slide`."""
    w_pt = emu_to_pt(prs.slide_width)
    h_pt = emu_to_pt(prs.slide_height)
    title_id = sec_slide.shapes.title.shape_id if sec_slide.shapes.title is not None else -1

    objects_to_carry: list[Any] = []
    for shp in sec_slide.shapes:
        if shp.shape_id == title_id:
            continue
        is_ev_obj = (
            shp.shape_type in {MSO_SHAPE_TYPE.PICTURE, MSO_SHAPE_TYPE.GROUP}
            or hasattr(shp, "image")
            or shp.has_table
            or getattr(shp, "has_chart", False)
            or "diagram" in shp._element.xml
        )
        if is_ev_obj and not _is_corner_logo(shp, w_pt, h_pt):
            objects_to_carry.append(shp)

    if not objects_to_carry:
        return 0

    # Shrink full-width primary body text box to left column if primary slide currently has no right-side visual
    prim_has_vis = any(
        (s.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(s, "image") or s.has_table or getattr(s, "has_chart", False))
        for s in prim_slide.shapes
        if not _is_corner_logo(s, w_pt, h_pt)
    )
    body_shp = _find_primary_body_shape(prim_slide)
    reposition_to_right = False
    if not prim_has_vis and body_shp is not None and emu_to_pt(body_shp.width) > w_pt * 0.58:
        body_shp.width = pt_to_emu(w_pt * 0.90 * 0.44)
        reposition_to_right = True

    max_sid = max([1] + [int(s.shape_id) for _, _, s in _iter_shapes_with_containers(prim_slide.shapes)])
    carried = 0
    for idx_o, shp in enumerate(objects_to_carry):
        cloned = copy.deepcopy(shp._element)
        for el in cloned.iter():
            if el.tag.endswith("cNvPr") and el.get("id") is not None:
                max_sid += 1
                el.set("id", str(max_sid))
        rid_map: dict[str, str] = {}
        for el in cloned.iter():
            for ak, av in list(el.attrib.items()):
                if ak.startswith(NS_R) and av in sec_slide.part.rels and av not in rid_map:
                    rel = sec_slide.part.rels[av]
                    if rel.is_external:
                        rid_map[av] = prim_slide.part.relate_to(rel.target_ref, rel.reltype, is_external=True)
                    else:
                        rid_map[av] = prim_slide.part.relate_to(rel.target_part, rel.reltype)
        _remap_xml_rids(cloned, rid_map)

        if reposition_to_right and len(objects_to_carry) == 1:
            xfrm = cloned.find(f".//{NS_P}xfrm") or cloned.find(f"{NS_P}spPr/{NS_A}xfrm") or cloned.find(f"{NS_P}grpSpPr/{NS_A}xfrm")
            if xfrm is not None:
                off = xfrm.find(f"{NS_A}off")
                ext = xfrm.find(f"{NS_A}ext")
                if off is not None and ext is not None and emu_to_pt(int(off.get("x", "0"))) < w_pt * 0.45:
                    off.set("x", str(pt_to_emu(w_pt * 0.49)))
                    if emu_to_pt(int(ext.get("cx", "0"))) > w_pt * 0.46:
                        ext.set("cx", str(pt_to_emu(w_pt * 0.46)))

        prim_slide.shapes._spTree.append(cloned)
        carried += 1
    return carried


def _refresh_slide_counters_safely(prs: Presentation) -> None:
    """Refresh `<a:fld type='slidenum'>`, `SLIDE_NUMBER` placeholders, and explicit delimited footer counters."""
    total_now = len(prs.slides)
    h_pt_now = emu_to_pt(prs.slide_height)

    for s_num, s_obj in enumerate(prs.slides, start=1):
        for shp in s_obj.shapes:
            if not shp.has_text_frame:
                continue
            # 1. Update real OOXML `<a:fld type="slidenum">` fields anywhere on the slide
            for fld in shp._element.findall(f".//{NS_A}fld"):
                if "slidenum" in str(fld.get("type", "")).lower():
                    t_el = fld.find(f"{NS_A}t")
                    if t_el is not None:
                        t_el.text = str(s_num)

            is_slidenum_ph = shp.is_placeholder and "SLIDE_NUMBER" in str(shp.placeholder_format.type)
            is_footer_ph = shp.is_placeholder and "FOOTER" in str(shp.placeholder_format.type)
            is_named_footer = shp.name == "AcademicFooterCounter" or (
                emu_to_pt(shp.top) >= h_pt_now * 0.91 and emu_to_pt(shp.height) <= h_pt_now * 0.08
            )
            if not (is_slidenum_ph or is_footer_ph or is_named_footer):
                continue

            for para in shp.text_frame.paragraphs:
                # Apply across contiguous run segments (never rewriting bare scientific fractions!)
                r_els = [ch for ch in para._p if (ch.tag.split("}")[-1] == "r")]
                if not r_els:
                    continue
                full_p = "".join((r.find(f"{NS_A}t").text or "") if r.find(f"{NS_A}t") is not None else "" for r in r_els)
                new_p: str | None = None
                if is_slidenum_ph and PURE_SLIDENUM_PH_RE.match(full_p):
                    new_p = PURE_SLIDENUM_PH_RE.sub(lambda m: f"{m.group(1)}{s_num}{m.group(3)}{total_now}{m.group(5)}", full_p)
                elif is_slidenum_ph and full_p.strip().isdigit():
                    new_p = str(s_num)
                elif DELIMITED_FOOTER_COUNTER_RE.search(full_p):
                    new_p = DELIMITED_FOOTER_COUNTER_RE.sub(
                        lambda m: f"{m.group(1)}{s_num}{m.group(3)}{total_now}{m.group(5)}", full_p
                    )
                if new_p is not None and new_p != full_p:
                    # Write updated counter into first run's `<a:t>` and clear trailing run texts in that footer paragraph
                    t0 = r_els[0].find(f"{NS_A}t")
                    if t0 is None:
                        t0 = etree.SubElement(r_els[0], f"{NS_A}t")
                    t0.text = new_p
                    for r_rest in r_els[1:]:
                        tr = r_rest.find(f"{NS_A}t")
                        if tr is not None:
                            tr.text = ""


def _valid_evidence_entry(e: Any) -> bool:
    if not isinstance(e, dict):
        return False
    sf = e.get("source_file")
    loc = e.get("locator")
    if sf is None or loc is None:
        return False
    return bool(str(sf).strip()) and bool(str(loc).strip())


def _dedup_evidence_links(links: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for lk in links:
        if not _valid_evidence_entry(lk):
            continue
        key = json.dumps(
            {
                "c": lk.get("claim_id") or lk.get("claim_or_element") or "",
                "s": str(lk["source_file"]).strip(),
                "l": str(lk["locator"]).strip(),
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        if key not in seen:
            seen.add(key)
            out.append(lk)
    return out


def _sync_edited_evidence_map(
    after_pptx: Path,
    ev_path: Path,
    input_pptx: Path,
    plan: dict[str, Any],
    per_sid_evidence: dict[int, list[dict[str, Any]]],
    untouched_sids: set[int],
    slide_id_map: dict[int, int] | None = None,
    alias_to_sid: dict[str, int] | None = None,
    claim_ledger: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Synchronize `slide_evidence_map.json`: separates `scientific_coverage_ratio` from `starting_deck_lineage`."""
    deck_info = inspect_pptx(after_pptx)
    pptx_hash = sha256_file(after_pptx)
    input_hash = sha256_file(input_pptx)
    id_remap = {int(k): int(v) for k, v in (slide_id_map or {}).items()}

    prior_by_sid: dict[int, list[dict[str, Any]]] = {}
    for cand in (ev_path, input_pptx.parent / "slide_evidence_map.json"):
        if cand.is_file():
            try:
                old_ev = json.loads(cand.read_text(encoding="utf-8"))
                if not old_ev.get("pptx_sha256") or old_ev.get("pptx_sha256") == input_hash:
                    for item in old_ev.get("slides", []):
                        if item.get("slide_id") is not None and isinstance(item.get("evidence_links"), list):
                            mapped_sid = id_remap.get(int(item["slide_id"]), int(item["slide_id"]))
                            prior_by_sid[mapped_sid] = [e for e in item["evidence_links"] if _valid_evidence_entry(e)]
                    if prior_by_sid:
                        break
            except Exception:
                pass

    explicit_by_sid: dict[int, list[dict[str, Any]]] = {}
    explicit_by_num: dict[int, list[dict[str, Any]]] = {}
    if isinstance(plan.get("slide_evidence_updates"), list):
        for u in plan["slide_evidence_updates"]:
            if not isinstance(u, dict) or not isinstance(u.get("evidence_links"), list):
                continue
            clean_lks = [e for e in u["evidence_links"] if _valid_evidence_entry(e)]
            if not clean_lks:
                continue
            if u.get("slide_alias") is not None and alias_to_sid and str(u["slide_alias"]) in alias_to_sid:
                raw_sid = alias_to_sid[str(u["slide_alias"])]
                mapped_sid = id_remap.get(raw_sid, raw_sid)
                explicit_by_sid.setdefault(mapped_sid, []).extend(clean_lks)
            elif u.get("slide_id") is not None:
                raw_sid = int(u["slide_id"])
                mapped_sid = id_remap.get(raw_sid, raw_sid)
                explicit_by_sid.setdefault(mapped_sid, []).extend(clean_lks)
            elif u.get("slide_number") is not None:
                explicit_by_num.setdefault(int(u["slide_number"]), []).extend(clean_lks)

    # Also ingest bindings from `claim_ledger` (keyed by `slide_id`, `slide_alias`, or `slide_number`)
    ledger_by_sid: dict[int, list[dict[str, Any]]] = {}
    ledger_by_num: dict[int, list[dict[str, Any]]] = {}
    claims_list = (claim_ledger or {}).get("claims") if isinstance(claim_ledger, dict) else None
    if not isinstance(claims_list, list) and isinstance(plan.get("claims"), list):
        claims_list = plan["claims"]
    if isinstance(claims_list, list):
        for cl in claims_list:
            if not isinstance(cl, dict) or not _valid_evidence_entry(cl):
                continue
            ev_rec = {
                "claim_id": cl.get("claim_id"),
                "claim_or_element": cl.get("surface") or cl.get("element") or cl.get("claim_id") or "claim",
                "source_file": str(cl["source_file"]).strip(),
                "locator": str(cl["locator"]).strip(),
                "metric": cl.get("metric"),
                "condition": cl.get("condition"),
                "unit": cl.get("unit"),
                "comparator": cl.get("comparator"),
                "verbatim_numbers": cl.get("verbatim_numbers", [cl["value"]] if cl.get("value") is not None else []),
            }
            if cl.get("slide_alias") and alias_to_sid and str(cl["slide_alias"]) in alias_to_sid:
                msid = id_remap.get(alias_to_sid[str(cl["slide_alias"])], alias_to_sid[str(cl["slide_alias"])])
                ledger_by_sid.setdefault(msid, []).append(ev_rec)
            elif cl.get("slide_id") is not None:
                msid = id_remap.get(int(cl["slide_id"]), int(cl["slide_id"]))
                ledger_by_sid.setdefault(msid, []).append(ev_rec)
            elif cl.get("slide_number") is not None:
                ledger_by_num.setdefault(int(cl["slide_number"]), []).append(ev_rec)

    slides_entries: list[dict[str, Any]] = []
    unmapped: list[int] = []
    lineage_only_slides: list[int] = []

    for s in deck_info["slides"]:
        s_num = int(s["slide_number"])
        sid = int(s["slide_id"])
        combined: list[dict[str, Any]] = []
        # Accumulate operation evidence + explicit updates + claim ledger (applies to BOTH modified and untouched slides!)
        combined.extend(per_sid_evidence.get(sid, []))
        combined.extend(explicit_by_sid.get(sid, []))
        combined.extend(explicit_by_num.get(s_num, []))
        combined.extend(ledger_by_sid.get(sid, []))
        combined.extend(ledger_by_num.get(s_num, []))

        # Carry over prior primary scientific links when slide was untouched (or when non-conflicting elements remain)
        if sid in prior_by_sid:
            prior_primary = [
                e for e in prior_by_sid[sid]
                if str(e.get("claim_or_element", "")) != "untouched_starting_slide"
                and Path(str(e.get("source_file", ""))).name != input_pptx.name
            ]
            if sid in untouched_sids or not combined:
                combined.extend(prior_primary)

        links = _dedup_evidence_links(combined)
        lineage_ref = f"{input_pptx.name}#slide_id={sid}" if sid in untouched_sids else None

        if not links and sid in untouched_sids:
            lineage_only_slides.append(s_num)
            links = [{
                "claim_or_element": "untouched_starting_slide",
                "source_file": input_pptx.name,
                "locator": lineage_ref,
                "lineage_only": True,
                "verbatim_numbers": [],
            }]

        if not links:
            unmapped.append(s_num)

        slides_entries.append({
            "slide_number": s_num,
            "slide_id": sid,
            "starting_deck_lineage": lineage_ref,
            "title": s.get("title", ""),
            "claim": s.get("title", ""),
            "evidence_links": links,
        })

    n_total = max(1, len(slides_entries))
    primary_mapped = len(slides_entries) - len(unmapped) - len(lineage_only_slides)
    ev_doc = {
        "pptx_sha256": pptx_hash,
        "slide_count": len(slides_entries),
        "coverage_ratio": round((len(slides_entries) - len(unmapped)) / n_total, 4),
        "primary_source_coverage_ratio": round(max(0, primary_mapped) / n_total, 4),
        "lineage_only_slides": lineage_only_slides,
        "unmapped_slides": unmapped,
        "slides": slides_entries,
    }
    ev_path.parent.mkdir(parents=True, exist_ok=True)
    ev_path.write_text(json.dumps(ev_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return ev_doc


def _verify_saved_presentation(pptx_path: Path, expected_slides: int) -> None:
    """Reopen staged `.pptx` to verify slide count, unique `slide_id`s, intact layouts, and ZIP entries."""
    verify_pptx_zip_integrity(pptx_path)
    reopened = Presentation(str(pptx_path))
    if len(reopened.slides) != expected_slides:
        raise RuntimeError(f"Reopened PPTX slide count {len(reopened.slides)} != expected {expected_slides}.")
    sids = [int(s.slide_id) for s in reopened.slides]
    if len(sids) != len(set(sids)):
        raise RuntimeError(f"Duplicate slide_ids detected in saved PPTX: {sids}")
    for idx, s in enumerate(reopened.slides, start=1):
        if s.slide_layout is None:
            raise RuntimeError(f"Slide {idx} lost its slide_layout relationship.")


def apply_edit_plan(
    input_pptx: Path,
    plan_path: Path,
    output_pptx: Path,
    ledger_path: Path | None = None,
    diff_dir: Path | None = None,
    base_dir_override: Path | None = None,
    source_bundle_path: Path | None = None,
    template_pptx: Path | None = None,
    claim_ledger: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute surgical edits against ORIGINAL `input_pptx` IDs first, then losslessly OPC-transplant if `template_pptx` is set."""
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    base_dir = (base_dir_override or plan_path.parent).resolve()
    out_dir = diff_dir or output_pptx.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    active_ledger = ledger_path or (out_dir / "version_ledger.json")
    ev_path = out_dir / "slide_evidence_map.json"

    tpl_to_bind = template_pptx
    if tpl_to_bind is None and plan.get("rebind_template_pptx"):
        tp = Path(str(plan["rebind_template_pptx"]))
        tpl_to_bind = tp if tp.is_absolute() else (base_dir / tp).resolve()
    if tpl_to_bind is not None and not tpl_to_bind.is_file():
        raise FileNotFoundError(f"Requested rebind template_pptx not found: {tpl_to_bind}")

    if not active_ledger.is_file():
        init_ev = input_pptx.parent / "slide_evidence_map.json"
        v0_entry = record_version_snapshot(
            active_ledger,
            input_pptx,
            version_tag="v0",
            rationale="Initial starting deck baseline",
            evidence_map_path=init_ev if init_ev.is_file() else None,
            source_bundle_path=source_bundle_path,
            expected_template_pptx=input_pptx,
        )
        parent_ver = v0_entry["version"]
        baseline_snap = Path(v0_entry["snapshot_pptx"])
    else:
        ledger_data = json.loads(active_ledger.read_text(encoding="utf-8"))
        parent_ver = ledger_data.get("active_version")
        parent_rec = next((v for v in ledger_data.get("versions", []) if v["version"] == parent_ver), None)
        cur_in_hash = sha256_file(input_pptx)
        if parent_rec and parent_rec.get("sha256") != cur_in_hash:
            ext_entry = record_version_snapshot(
                active_ledger,
                input_pptx,
                rationale="External input deck state prior to edit",
                source_bundle_path=source_bundle_path,
                expected_template_pptx=input_pptx,
            )
            parent_ver = ext_entry["version"]
            baseline_snap = Path(ext_entry["snapshot_pptx"])
        else:
            baseline_snap = Path(parent_rec["snapshot_pptx"]) if parent_rec else input_pptx

    # 1. Open ORIGINAL `input_pptx` directly so all `slide_id` and `shape_id` addresses match inventory 1-to-1!
    prs = Presentation(str(input_pptx))
    high_water_slide_id = max([255] + [int(el.id) for el in prs.slides._sldIdLst])
    alias_to_sid: dict[str, int] = {}

    lang = str(plan.get("language", "zh"))
    default_font = "Microsoft YaHei" if lang.startswith("zh") else "Calibri"
    footer_text = str(plan.get("footer_text", "")).strip()

    operations = plan.get("operations", [])
    op_logs: list[dict[str, Any]] = []
    per_sid_evidence: dict[int, list[dict[str, Any]]] = {}
    missing_figures: list[str] = []
    all_fit_errors: list[dict[str, Any]] = []

    for step_no, op in enumerate(operations, start=1):
        op_type = str(op.get("op", "")).lower().strip()

        if op_type == "update_slide":
            idx = _resolve_target_slide_index(prs, op, alias_to_sid=alias_to_sid, step_no=step_no)
            slide = prs.slides[idx]
            upd_info = _apply_update_slide(prs, slide, op, base_dir, step_no=step_no, slide_number=idx + 1)
            if upd_info.get("missing_figure_error"):
                missing_figures.append(str(upd_info["missing_figure_error"]))
            all_fit_errors.extend(upd_info.get("fit_errors", []))
            if isinstance(op.get("evidence"), list):
                per_sid_evidence.setdefault(int(slide.slide_id), []).extend(op["evidence"])
            op_logs.append({
                "step": step_no,
                "op": op_type,
                "slide_id": int(slide.slide_id),
                "slide_index": idx + 1,
                "replacements_made": upd_info.get("replacements_made", 0),
                "chart_updates": len(upd_info.get("chart_updates_applied", [])),
                "rationale": str(op.get("rationale", "")),
            })

        elif op_type == "update_chart_data":
            idx = _resolve_target_slide_index(prs, op, alias_to_sid=alias_to_sid, step_no=step_no)
            slide = prs.slides[idx]
            c_items = op.get("updates") if isinstance(op.get("updates"), list) else [op]
            c_logs = _apply_native_chart_updates(slide, c_items, default_shape_id=op.get("target_shape_id"), step_no=step_no)
            if isinstance(op.get("evidence"), list):
                per_sid_evidence.setdefault(int(slide.slide_id), []).extend(op["evidence"])
            op_logs.append({
                "step": step_no,
                "op": op_type,
                "slide_id": int(slide.slide_id),
                "slide_index": idx + 1,
                "chart_updates": c_logs,
                "rationale": str(op.get("rationale", "")),
            })

        elif op_type in {"replace_figure", "insert_figure"}:
            idx = _resolve_target_slide_index(prs, op, alias_to_sid=alias_to_sid, step_no=step_no)
            slide = prs.slides[idx]
            vis_res = _apply_replace_or_insert_figure(
                prs,
                slide,
                op,
                base_dir,
                replace_existing=(op_type == "replace_figure"),
                step_no=step_no,
                slide_number=idx + 1,
            )
            if isinstance(vis_res, dict):
                if vis_res.get("missing_figure_error"):
                    missing_figures.append(str(vis_res["missing_figure_error"]))
                all_fit_errors.extend(vis_res.get("fit_errors", []))
            if isinstance(op.get("evidence"), list):
                per_sid_evidence.setdefault(int(slide.slide_id), []).extend(op["evidence"])
            op_logs.append({
                "step": step_no,
                "op": op_type,
                "slide_id": int(slide.slide_id),
                "slide_index": idx + 1,
                "rationale": str(op.get("rationale", "")),
            })

        elif op_type == "insert_slide":
            pos = int(op.get("position", len(prs.slides) + 1))
            s_spec = op.get("slide") if isinstance(op.get("slide"), dict) else op
            role = str(s_spec.get("narrative_role", "content"))
            has_vis = bool(isinstance(s_spec.get("figure"), dict) or isinstance(s_spec.get("table"), dict))
            layout = select_slide_layout(
                prs,
                s_spec.get("layout"),
                role,
                has_vis,
                master_index=s_spec.get("master_index", op.get("master_index")),
                layout_index=s_spec.get("layout_index", op.get("layout_index")),
                strict_layout=bool(s_spec.get("strict_layout", op.get("strict_layout", False))),
            )
            new_slide = add_slide_collision_safe(prs, layout, min_slide_id_exclusive=high_water_slide_id)
            high_water_slide_id = max(high_water_slide_id, int(new_slide.slide_id))
            alias_name = op.get("slide_alias") or s_spec.get("slide_alias")
            if alias_name:
                alias_to_sid[str(alias_name).strip()] = int(new_slide.slide_id)

            rep = populate_slide_from_spec(
                prs=prs,
                slide=new_slide,
                s_spec=s_spec,
                slide_number=pos,
                total_slides=len(prs.slides),
                footer_text=footer_text,
                base_dir=base_dir,
                using_custom_template=True,
                default_font_name=default_font,
            )
            if isinstance(rep.get("visual"), dict) and rep["visual"].get("missing_figure_error"):
                missing_figures.append(str(rep["visual"]["missing_figure_error"]))
            all_fit_errors.extend(rep.get("fit_errors", []))
            ev_ins = s_spec.get("evidence") or op.get("evidence")
            if isinstance(ev_ins, list):
                per_sid_evidence.setdefault(int(new_slide.slide_id), []).extend(ev_ins)

            sld_id_lst = prs.slides._sldIdLst
            new_el = sld_id_lst[-1]
            sld_id_lst.remove(new_el)
            clamped_idx = max(0, min(pos - 1, len(sld_id_lst)))
            sld_id_lst.insert(clamped_idx, new_el)
            op_logs.append({
                "step": step_no,
                "op": op_type,
                "slide_id": int(new_slide.slide_id),
                "slide_alias": str(alias_name) if alias_name else None,
                "inserted_at": clamped_idx + 1,
                "rationale": str(op.get("rationale", "")),
            })

        elif op_type == "delete_slide":
            idx = _resolve_target_slide_index(prs, op, alias_to_sid=alias_to_sid, step_no=step_no)
            del_sid = _delete_slide_at_index(prs, idx)
            high_water_slide_id = max(high_water_slide_id, del_sid)
            per_sid_evidence.pop(del_sid, None)
            op_logs.append({
                "step": step_no,
                "op": op_type,
                "deleted_slide_id": del_sid,
                "old_index": idx + 1,
                "rationale": str(op.get("rationale", "")),
            })

        elif op_type == "merge_slides":
            p_idx = _resolve_target_slide_index(prs, op, prefix="primary_", alias_to_sid=alias_to_sid, step_no=step_no)
            s_idx = _resolve_target_slide_index(prs, op, prefix="secondary_", alias_to_sid=alias_to_sid, step_no=step_no)
            if p_idx == s_idx:
                raise ValueError(f"Step {step_no}: merge_slides requires distinct primary and secondary slides.")
            prim_slide = prs.slides[p_idx]
            sec_slide = prs.slides[s_idx]
            sec_sid = int(sec_slide.slide_id)

            # Inspect secondary slide for evidence-bearing non-text objects before allowing deletion!
            w_pt_m = emu_to_pt(prs.slide_width)
            h_pt_m = emu_to_pt(prs.slide_height)
            sec_ev_kinds: list[str] = []
            for shp in sec_slide.shapes:
                if shp.has_table:
                    sec_ev_kinds.append(f"table(shape_id={shp.shape_id})")
                elif getattr(shp, "has_chart", False):
                    sec_ev_kinds.append(f"chart(shape_id={shp.shape_id})")
                elif "diagram" in shp._element.xml:
                    sec_ev_kinds.append(f"smartart(shape_id={shp.shape_id})")
                elif shp.shape_type == MSO_SHAPE_TYPE.GROUP:
                    sec_ev_kinds.append(f"group(shape_id={shp.shape_id})")
                elif (shp.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(shp, "image")) and not _is_corner_logo(shp, w_pt_m, h_pt_m):
                    sec_ev_kinds.append(f"picture(shape_id={shp.shape_id})")

            sec_policy = str(op.get("secondary_objects_policy") or "").lower().strip()
            has_explicit_replacement_vis = isinstance(op.get("figure"), dict) or isinstance(op.get("table"), dict)
            if sec_ev_kinds and not has_explicit_replacement_vis and sec_policy not in {"carry", "drop_authorized"}:
                raise ValueError(
                    f"Step {step_no}: merge_slides secondary slide (slide_id={sec_sid}) contains evidence-bearing objects "
                    f"{sec_ev_kinds}; specify secondary_objects_policy='carry' or 'drop_authorized' (or supply merged figure/table)."
                )

            carried_count = 0
            if sec_policy == "carry":
                carried_count = _carry_secondary_objects_onto_primary(prs, prim_slide, sec_slide)

            if op.get("speaker_notes") is None:
                p_notes = extract_notes_text(prim_slide)
                s_notes = extract_notes_text(sec_slide)
                if p_notes or s_notes:
                    op = dict(op)
                    op["speaker_notes"] = f"{p_notes}\n{s_notes}".strip()

            upd_info = _apply_update_slide(prs, prim_slide, op, base_dir, step_no=step_no, slide_number=p_idx + 1)
            if upd_info.get("missing_figure_error"):
                missing_figures.append(str(upd_info["missing_figure_error"]))
            all_fit_errors.extend(upd_info.get("fit_errors", []))
            if sec_sid in per_sid_evidence:
                per_sid_evidence.setdefault(int(prim_slide.slide_id), []).extend(per_sid_evidence.pop(sec_sid))
            if isinstance(op.get("evidence"), list):
                per_sid_evidence.setdefault(int(prim_slide.slide_id), []).extend(op["evidence"])

            for cur_i, s in enumerate(prs.slides):
                if int(s.slide_id) == sec_sid:
                    del_s = _delete_slide_at_index(prs, cur_i)
                    high_water_slide_id = max(high_water_slide_id, del_s)
                    break

            op_logs.append({
                "step": step_no,
                "op": op_type,
                "slide_id": int(prim_slide.slide_id),
                "kept_slide_id": int(prim_slide.slide_id),
                "merged_deleted_slide_id": sec_sid,
                "carried_secondary_objects": carried_count,
                "rationale": str(op.get("rationale", "")),
            })

        elif op_type == "reorder_slides":
            sld_id_lst = prs.slides._sldIdLst
            cur_els = list(sld_id_lst)
            cur_sids = [int(el.id) for el in cur_els]
            if isinstance(op.get("new_order_slide_ids"), list):
                req_sids = [
                    alias_to_sid[str(sid).strip()]
                    if (isinstance(sid, str) and not str(sid).strip().isdigit() and str(sid).strip() in alias_to_sid)
                    else int(sid)
                    for sid in op["new_order_slide_ids"]
                ]
                if len(req_sids) != len(cur_sids) or set(req_sids) != set(cur_sids):
                    raise ValueError(f"Step {step_no}: new_order_slide_ids {req_sids} must be an exact permutation of {cur_sids}.")
                by_sid = {int(el.id): el for el in cur_els}
                ordered_els = [by_sid[sid] for sid in req_sids]
            elif isinstance(op.get("new_order"), list):
                order_nums = [int(n) for n in op["new_order"]]
                if len(order_nums) != len(cur_els) or sorted(order_nums) != list(range(1, len(cur_els) + 1)):
                    raise ValueError(f"Step {step_no}: reorder_slides new_order {order_nums} must be a permutation of 1..{len(cur_els)}.")
                ordered_els = [cur_els[n - 1] for n in order_nums]
            else:
                raise ValueError(f"Step {step_no}: reorder_slides requires 'new_order' (1-based indices) or 'new_order_slide_ids'.")
            for el in cur_els:
                sld_id_lst.remove(el)
            for el in ordered_els:
                sld_id_lst.append(el)
            op_logs.append({"step": step_no, "op": op_type, "slide_count": len(ordered_els), "rationale": str(op.get("rationale", ""))})

        else:
            raise ValueError(f"Step {step_no}: unsupported edit operation {op_type!r}.")

    ref_warnings = _reconcile_slide_reference_graph(prs)
    structural_ops = {"insert_slide", "delete_slide", "merge_slides", "reorder_slides"}
    if any(item["op"] in structural_ops for item in op_logs) or tpl_to_bind is not None:
        _refresh_slide_counters_safely(prs)

    expected_final_count = len(prs.slides)
    output_pptx.parent.mkdir(parents=True, exist_ok=True)

    # Save edited source-based checkpoint FIRST before optional OPC template rebinding!
    rebind_info: dict[str, Any] | None = None
    incomplete_rebinding_error: str | None = None
    effective_target_template: Path | None = None

    if tpl_to_bind is not None and tpl_to_bind.resolve() != input_pptx.resolve():
        edited_checkpoint = out_dir / ".edited_pre_rebind_checkpoint.pptx"
        prs.save(str(edited_checkpoint))
        _verify_saved_presentation(edited_checkpoint, expected_final_count)
        try:
            rebind_info = opc_transplant_to_template(edited_checkpoint, tpl_to_bind, output_pptx)
            _verify_saved_presentation(output_pptx, expected_final_count)
            effective_target_template = tpl_to_bind
            try:
                edited_checkpoint.unlink()
            except OSError:
                pass
        except Exception as exc:
            # Keep verified edited source-based checkpoint & report incomplete rebinding honestly!
            incomplete_rebinding_error = f"OPC template rebinding to '{tpl_to_bind.name}' incomplete ({exc}); kept verified edited source deck."
            import shutil

            shutil.copy2(edited_checkpoint, output_pptx)
            _verify_saved_presentation(output_pptx, expected_final_count)
            effective_target_template = None
    else:
        prs.save(str(output_pptx))
        _verify_saved_presentation(output_pptx, expected_final_count)

    diff_json_path = out_dir / "slide_diff_report.json"
    diff_md_path = out_dir / "slide_diff_report.md"
    diff_report = compute_deck_diff(
        baseline_snap,
        output_pptx,
        edit_plan=plan,
        resolved_op_logs=op_logs,
        slide_id_map=rebind_info["slide_id_map"] if rebind_info else None,
        target_template_pptx=effective_target_template,
    )
    diff_json_path.write_text(json.dumps(diff_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    diff_md_path.write_text(format_diff_markdown(diff_report), encoding="utf-8")

    untouched_sids = {int(u["slide_id"]) for u in diff_report.get("slides_untouched", [])}
    ev_doc = _sync_edited_evidence_map(
        after_pptx=output_pptx,
        ev_path=ev_path,
        input_pptx=input_pptx,
        plan=plan,
        per_sid_evidence=per_sid_evidence,
        untouched_sids=untouched_sids,
        slide_id_map=rebind_info["slide_id_map"] if rebind_info else None,
        alias_to_sid=alias_to_sid,
        claim_ledger=claim_ledger,
    )

    ver_entry = record_version_snapshot(
        ledger_path=active_ledger,
        pptx_path=output_pptx,
        version_tag=plan.get("version_tag"),
        parent_version=parent_ver,
        rationale=str(plan.get("summary_rationale", plan.get("rationale", f"Applied {len(op_logs)} surgical edit operations"))),
        diff_report_path=diff_json_path,
        evidence_map_path=ev_path,
        source_bundle_path=source_bundle_path,
        expected_template_pptx=effective_target_template or input_pptx,
        target_slide_count=plan.get("target_slide_count"),
    )

    has_issues = bool(missing_figures or all_fit_errors or incomplete_rebinding_error)
    return {
        "status": "partial" if has_issues else "edited",
        "version": ver_entry["version"],
        "parent_version": parent_ver,
        "rebound_to_template": str(effective_target_template.resolve()) if effective_target_template else None,
        "incomplete_rebinding_error": incomplete_rebinding_error,
        "output_pptx": str(output_pptx.resolve()),
        "pptx_sha256": ver_entry["sha256"],
        "slide_count_before": diff_report["slide_count_before"],
        "slide_count_after": diff_report["slide_count_after"],
        "master_integrity": diff_report["master_integrity"],
        "target_template_conformance": diff_report["target_template_conformance"],
        "diff_summary": diff_report["summary"],
        "diff_report_json": str(diff_json_path.resolve()),
        "diff_report_md": str(diff_md_path.resolve()),
        "version_ledger_json": str(active_ledger.resolve()),
        "slide_evidence_map": str(ev_path.resolve()),
        "evidence_coverage_ratio": ev_doc["coverage_ratio"],
        "primary_source_coverage_ratio": ev_doc["primary_source_coverage_ratio"],
        "unmapped_slides": ev_doc["unmapped_slides"],
        "missing_figures": missing_figures,
        "fit_errors": all_fit_errors,
        "reference_graph_warnings": ref_warnings,
        "operations_applied": op_logs,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Surgical PPTX deck editor with lossless OPC template rebinding v4.0")
    ap.add_argument("--input", type=Path, required=True, help="Starting .pptx deck")
    ap.add_argument("--plan", type=Path, required=True, help="Declarative edit_plan.json")
    ap.add_argument("--output", type=Path, required=True, help="Updated output .pptx path")
    ap.add_argument("--template", type=Path, default=None, help="Optional target template .pptx to rebind master/layouts")
    ap.add_argument("--ledger", type=Path, default=None, help="Optional version_ledger.json path")
    ap.add_argument("--diff-dir", type=Path, default=None, help="Directory for slide_diff_report.json/.md")
    ap.add_argument("--claim-ledger", type=Path, default=None, help="Optional claim_ledger.json path")
    args = ap.parse_args()

    cl = json.loads(args.claim_ledger.read_text(encoding="utf-8")) if (args.claim_ledger and args.claim_ledger.is_file()) else None
    res = apply_edit_plan(args.input, args.plan, args.output, args.ledger, args.diff_dir, template_pptx=args.template, claim_ledger=cl)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["status"] == "edited" else 1


if __name__ == "__main__":
    raise SystemExit(main())
