#!/usr/bin/env python3
"""Master/Layout-Faithful Academic PPTX Deck Builder with Positive Fit Verification (v4.0).

Key v4.0 upgrades (closing Codex v3 P1.1 findings):
1. Strict Typed Placeholder Assignment (`_assign_slide_placeholders`):
   - Validates explicit `body_placeholder_idx`, `visual_placeholder_idx`, `figure_placeholder_idx`, and
     `table_placeholder_idx` against OOXML placeholder types; guarantees distinct placeholder identities.
   - Detects separate figure and table placeholders when both exist on a layout.
   - Preserves native `PICTURE`/`OBJECT` placeholder slot geometry on visual-only slides instead of deleting it.
   - Clamps narrow text-only placeholder width expansion to remaining right-side canvas space (`w_pt * 0.95 - left`).
   - Supports figures/tables on `title`-role slides as well as content slides.
   - Enforces exact, non-fallback resolution when `strict_layout=True`.
2. Inherited Footer & Reserved Layout Geometry Awareness:
   - Detects master/layout `<p:hf>`, `FOOTER`, and `SLIDE_NUMBER` shapes (respecting `showMasterSp="0"`)
     and reserves bottom footer margin dynamically so content slots never collide with inherited footers.
3. Positive Measured Fit Enforcement (`fit_errors`):
   - Computes actual margin-, indent-, and span-aware wrapped heights for titles, body bullets, captions,
     and merged-aware table cells, returning structured `fit_errors` (`slide`, `element`, `excess_height_pt`)
     whenever content exceeds box height at readability floors (`title>=20pt`, `body>=14pt`, `table>=11pt`, `caption>=10.5pt`).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import zipfile
from pathlib import Path
from typing import Any

from PIL import Image  # type: ignore
from pptx import Presentation  # type: ignore
from pptx.dml.color import RGBColor  # type: ignore
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN  # type: ignore
from pptx.opc.packuri import PackURI  # type: ignore
from pptx.util import Inches, Pt  # type: ignore

from deck_planner import export_evidence_map

EMU_PER_PT = 12700
BOLD_SPAN_RE = re.compile(r"(\*\*[^*]+\*\*)")

MIN_TITLE_PT = 20.0
MIN_BODY_PT = 14.0
MIN_SUBBODY_PT = 13.0
MIN_TABLE_PT = 11.0
MIN_CAPTION_PT = 10.5

PICTURE_ONLY_TOKENS = ("PICTURE", "BITMAP")
TABLE_ONLY_TOKENS = ("TABLE",)
CHART_ONLY_TOKENS = ("CHART",)
VISUAL_ONLY_TOKENS = ("PICTURE", "BITMAP", "CHART", "TABLE", "MEDIA_CLIP")
OBJECT_FLEX_TOKENS = ("OBJECT",)
TEXT_ONLY_TOKENS = ("BODY", "SUBTITLE", "VERTICAL_BODY")
META_PH_TOKENS = ("FOOTER", "SLIDE_NUMBER", "DATE", "HEADER")


def pt_to_emu(pt_val: float) -> int:
    return int(round(pt_val * EMU_PER_PT))


def emu_to_pt(emu_val: int | float) -> float:
    return float(emu_val) / EMU_PER_PT


def _is_cjk_heavy(text: str) -> bool:
    cjk_chars = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return cjk_chars >= max(3, int(len(text) * 0.18))


def estimate_wrapped_lines(
    paragraphs: list[str],
    box_width_pt: float,
    font_pt: float,
    horiz_margin_pt: float = 14.0,
    levels: list[int] | None = None,
) -> int:
    """Estimate wrapped visual line count across paragraphs accounting for margins and indent levels."""
    base_usable_w = max(8.0, box_width_pt - max(0.0, horiz_margin_pt))
    total_lines = 0
    for idx, p in enumerate(paragraphs):
        clean = re.sub(r"\*\*([^*]+)\*\*", r"\1", str(p))
        for sub_ln in clean.splitlines() or [""]:
            s_clean = sub_ln.strip()
            if not s_clean:
                continue
            lvl = levels[idx] if (levels and idx < len(levels)) else 0
            usable_w = max(6.0, base_usable_w - (lvl * font_pt * 1.25))
            em_width = 0.0
            for ch in s_clean:
                if "\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef":
                    em_width += font_pt * 1.04
                elif ch.isupper():
                    em_width += font_pt * 0.66
                elif ch.isdigit():
                    em_width += font_pt * 0.58
                else:
                    em_width += font_pt * 0.54
            lines = max(1, int(math.ceil(em_width / usable_w)))
            total_lines += lines
    return max(1, total_lines)


def measure_text_height_pt(
    paragraphs: list[str],
    box_width_pt: float,
    font_pt: float,
    line_spacing: float = 1.32,
    para_gap_pt: float = 5.0,
    horiz_margin_pt: float = 14.0,
    vert_margin_pt: float = 8.0,
    levels: list[int] | None = None,
) -> tuple[int, float]:
    n_paras = max(1, len([p for p in paragraphs if str(p).strip()]))
    lines = estimate_wrapped_lines(paragraphs, box_width_pt, font_pt, horiz_margin_pt=horiz_margin_pt, levels=levels)
    needed_h = vert_margin_pt + lines * (font_pt * line_spacing) + max(0, n_paras - 1) * para_gap_pt
    return lines, round(needed_h, 2)


def choose_fitting_font_pt(
    paragraphs: list[str],
    box_width_pt: float,
    box_height_pt: float,
    preferred_pt: float,
    floor_pt: float,
    line_spacing: float = 1.32,
    para_gap_pt: float = 5.0,
    horiz_margin_pt: float = 14.0,
    vert_margin_pt: float = 8.0,
    levels: list[int] | None = None,
) -> tuple[float, bool, float]:
    """Step down font size in 0.5pt increments down to `floor_pt`; return `(chosen_pt, fits, excess_height_pt)`."""
    avail_h = max(1.0, float(box_height_pt))
    if box_width_pt <= horiz_margin_pt + 4.0:
        _, floor_h = measure_text_height_pt(
            paragraphs, box_width_pt, floor_pt, line_spacing, para_gap_pt, horiz_margin_pt, vert_margin_pt, levels
        )
        return round(floor_pt, 1), False, round(max(1.0, floor_h - avail_h), 2)

    cur_pt = preferred_pt
    while cur_pt >= floor_pt - 1e-6:
        _, needed_h = measure_text_height_pt(
            paragraphs, box_width_pt, cur_pt, line_spacing, para_gap_pt, horiz_margin_pt, vert_margin_pt, levels
        )
        if needed_h <= avail_h:
            return round(cur_pt, 1), True, 0.0
        cur_pt -= 0.5

    _, floor_needed_h = measure_text_height_pt(
        paragraphs, box_width_pt, floor_pt, line_spacing, para_gap_pt, horiz_margin_pt, vert_margin_pt, levels
    )
    excess_h = round(max(0.0, floor_needed_h - avail_h), 2)
    return round(floor_pt, 1), excess_h <= 0.0, excess_h


def write_formatted_runs(
    paragraph: Any,
    raw_text: str,
    font_size_pt: float | None = None,
    font_name: str | None = None,
    rgb_color: RGBColor | None = None,
    base_bold: bool = False,
) -> None:
    """Populate a paragraph supporting inline `**bold**` markers while preserving template inheritance when unset."""
    for r in list(paragraph.runs):
        paragraph._p.remove(r._r)
    for tag in ("fld", "br"):
        for node in list(paragraph._p.findall(f"{{http://schemas.openxmlformats.org/drawingml/2006/main}}{tag}")):
            paragraph._p.remove(node)

    tokens = [tok for tok in BOLD_SPAN_RE.split(str(raw_text)) if tok]
    if not tokens:
        tokens = [""]

    for tok in tokens:
        is_bold_span = tok.startswith("**") and tok.endswith("**") and len(tok) > 4
        clean_tok = tok[2:-2] if is_bold_span else tok
        run = paragraph.add_run()
        run.text = clean_tok
        if is_bold_span or base_bold:
            run.font.bold = True
        if font_size_pt is not None:
            run.font.size = Pt(font_size_pt)
        if font_name is not None:
            run.font.name = font_name
        if rgb_color is not None:
            run.font.color.rgb = rgb_color


def cleanup_presentation_slide_refs(prs: Presentation, deleted_sid: int, deleted_r_id: str) -> None:
    """Purge references to a deleted slide and prune any resulting empty section or custom-show containers."""
    root = prs._element
    sid_str = str(deleted_sid)
    for node in list(root.iter()):
        local = node.tag.split("}")[-1] if "}" in node.tag else node.tag
        if local == "sldId" and node is not prs.slides._sldIdLst and node.getparent() is not prs.slides._sldIdLst:
            if node.get("id") == sid_str and node.getparent() is not None:
                node.getparent().remove(node)
        elif local == "sld":
            for attr_k, attr_v in list(node.attrib.items()):
                if attr_k.endswith("id") and attr_v == deleted_r_id and node.getparent() is not None:
                    node.getparent().remove(node)
                    break

    # Prune empty section / customShow containers bottom-up
    for pass_local in ("sldIdLst", "section", "sectionLst", "sldLst", "custShow", "custShowLst"):
        for node in list(root.iter()):
            if node is prs.slides._sldIdLst:
                continue
            local = node.tag.split("}")[-1] if "}" in node.tag else node.tag
            if local != pass_local or node.getparent() is None:
                continue
            if local in ("sldIdLst", "sldLst", "sectionLst", "custShowLst") and len(node) == 0:
                node.getparent().remove(node)
            elif local == "section":
                has_entries = any(
                    (ch.tag.split("}")[-1] == "sldIdLst" and len(ch) > 0) for ch in node
                )
                if not has_entries:
                    node.getparent().remove(node)
            elif local == "custShow":
                has_entries = any(
                    (ch.tag.split("}")[-1] == "sldLst" and len(ch) > 0) for ch in node
                )
                if not has_entries:
                    node.getparent().remove(node)


def add_slide_collision_safe(prs: Presentation, layout: Any, min_slide_id_exclusive: int | None = None) -> Any:
    """Add a slide ensuring unique `/ppt/slides/slideN.xml` PackURI and optional monotonic `<p:sldId id>`."""
    slide_num_re = re.compile(r"^/ppt/slides/slide(\d+)\.xml$", re.IGNORECASE)
    existing_uris: set[str] = set()
    max_num = 0
    for part in prs.part.package.iter_parts():
        p_str = str(part.partname)
        existing_uris.add(p_str.lower())
        m = slide_num_re.match(p_str)
        if m:
            max_num = max(max_num, int(m.group(1)))

    new_slide = prs.slides.add_slide(layout)
    cur_uri = str(new_slide.part.partname).lower()
    same_count = sum(1 for p in prs.part.package.iter_parts() if str(p.partname).lower() == cur_uri)
    if same_count > 1 or (cur_uri in existing_uris):
        safe_uri = PackURI(f"/ppt/slides/slide{max_num + 1}.xml")
        new_slide.part.partname = safe_uri

    if min_slide_id_exclusive is not None:
        sld_el = prs.slides._sldIdLst[-1]
        cur_sid = int(sld_el.id)
        if cur_sid <= min_slide_id_exclusive:
            existing_sids = {int(el.id) for el in prs.slides._sldIdLst[:-1]}
            cand_sid = min_slide_id_exclusive + 1
            while cand_sid in existing_sids:
                cand_sid += 1
            sld_el.set("id", str(cand_sid))

    return new_slide


def verify_pptx_zip_integrity(pptx_path: Path) -> None:
    """Verify the saved `.pptx` archive has zero duplicate ZIP entries."""
    with zipfile.ZipFile(pptx_path, "r") as zf:
        names = zf.namelist()
    seen: set[str] = set()
    dups: list[str] = []
    for n in names:
        low = n.lower()
        if low in seen:
            dups.append(n)
        seen.add(low)
    if dups:
        raise RuntimeError(f"Saved PPTX contains duplicate ZIP part entries: {dups}")


def write_speaker_notes_safe(slide: Any, text: str) -> bool:
    """Write speaker notes to `notes_slide.notes_text_frame` without touching extra notes graphics."""
    notes_slide = slide.notes_slide
    ntf = notes_slide.notes_text_frame
    if ntf is not None:
        ntf.text = text
        return True
    sp = notes_slide.shapes._spTree.add_textbox(
        notes_slide.shapes._next_shape_id,
        "NotesFallbackBox",
        Inches(0.5),
        Inches(4.5),
        Inches(6.5),
        Inches(4.0),
    )
    box = notes_slide.shapes._shape_factory(sp)
    box.text_frame.word_wrap = True
    box.text_frame.text = text
    return False


def clear_all_slides_preserve_masters(prs: Presentation) -> int:
    """Remove sample/demo slides from an external `template.pptx` while keeping masters & layouts 100% intact."""
    sld_id_lst = prs.slides._sldIdLst
    removed = 0
    for sld_id in list(sld_id_lst):
        del_sid = int(sld_id.id)
        r_id = sld_id.rId
        prs.part.drop_rel(r_id)
        sld_id_lst.remove(sld_id)
        cleanup_presentation_slide_refs(prs, del_sid, r_id)
        removed += 1
    return removed


def create_default_academic_template(output_template_path: Path | None = None, language: str = "zh") -> Presentation:
    """Create a clean 16:9 widescreen presentation styled with an academic typography & master palette."""
    prs = Presentation()
    orig_w = float(prs.slide_width)
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    w_scale = float(prs.slide_width) / max(1.0, orig_w)

    font_family = "Microsoft YaHei" if language.startswith("zh") else "Calibri"
    try:
        from lxml import etree  # type: ignore

        for lay in prs.slide_layouts:
            for shp in lay.shapes:
                if shp.left is not None and shp.width is not None:
                    nl, nt, nw, nh = int(round(shp.left * w_scale)), int(shp.top), int(round(shp.width * w_scale)), int(shp.height)
                    shp.left, shp.top, shp.width, shp.height = nl, nt, nw, nh

        for master in prs.slide_masters:
            for rel in master.part.rels.values():
                if "theme" in rel.reltype:
                    root = etree.fromstring(rel.target_part.blob)
                    ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
                    for node in root.xpath(".//a:fontScheme//a:latin", namespaces=ns):
                        node.set("typeface", "Calibri")
                    for node in root.xpath(".//a:fontScheme//a:ea", namespaces=ns):
                        node.set("typeface", font_family)
                    acc1 = root.xpath(".//a:clrScheme/a:accent1/a:srgbClr", namespaces=ns)
                    if acc1:
                        acc1[0].set("val", "0072B2")
                    dk1 = root.xpath(".//a:clrScheme/a:dk1/a:sysClr", namespaces=ns)
                    if not dk1:
                        dk1_s = root.xpath(".//a:clrScheme/a:dk1/a:srgbClr", namespaces=ns)
                        if dk1_s:
                            dk1_s[0].set("val", "0F172A")
                    rel.target_part._blob = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    except Exception:
        pass

    if output_template_path:
        output_template_path.parent.mkdir(parents=True, exist_ok=True)
        prs.save(str(output_template_path))
    return prs


def _layout_has_dedicated_visual_slot(layout: Any) -> bool:
    non_meta = 0
    for ph in layout.placeholders:
        ptype = str(ph.placeholder_format.type)
        if any(k in ptype for k in ("TITLE",) + META_PH_TOKENS):
            continue
        if any(k in ptype for k in VISUAL_ONLY_TOKENS):
            return True
        non_meta += 1
    return non_meta >= 2


def select_slide_layout(
    prs: Presentation,
    requested_layout: str | None,
    role: str,
    has_visual: bool,
    master_index: int | None = None,
    layout_index: int | None = None,
    strict_layout: bool = False,
) -> Any:
    """Select `slide_layout` by master/layout index, exact name (strict when `strict_layout=True`), or role/visuals."""
    if master_index is not None:
        if not (0 <= int(master_index) < len(prs.slide_masters)):
            raise ValueError(f"master_index={master_index} out of range (0..{len(prs.slide_masters) - 1}).")
        m_layouts = list(prs.slide_masters[int(master_index)].slide_layouts)
        if layout_index is not None:
            if not (0 <= int(layout_index) < len(m_layouts)):
                raise ValueError(f"layout_index={layout_index} out of range (0..{len(m_layouts) - 1}) on master {master_index}.")
            return m_layouts[int(layout_index)]
        layouts = m_layouts
    else:
        layouts = [lay for m in prs.slide_masters for lay in m.slide_layouts] or list(prs.slide_layouts)
        if layout_index is not None:
            if not (0 <= int(layout_index) < len(layouts)):
                raise ValueError(f"layout_index={layout_index} out of range (0..{len(layouts) - 1}).")
            return layouts[int(layout_index)]

    if not layouts:
        raise RuntimeError("Presentation template contains zero slide_layouts.")

    if strict_layout:
        if not requested_layout or not str(requested_layout).strip():
            raise ValueError("strict_layout=True requires an explicit 'layout' name or 'layout_index'.")
        req_low = str(requested_layout).strip().lower()
        exact_hits = [lay for lay in layouts if lay.name.strip().lower() == req_low]
        if not exact_hits:
            raise ValueError(
                f"strict_layout=True: layout '{requested_layout}' not found; available layouts: {[l.name for l in layouts]}"
            )
        if len(exact_hits) > 1 and master_index is None and layout_index is None:
            raise ValueError(
                f"strict_layout=True: layout '{requested_layout}' matched {len(exact_hits)} layouts across masters; specify master_index."
            )
        return exact_hits[0]

    is_generic_default = (requested_layout or "").strip().lower() in {"", "title and content"}
    if has_visual and is_generic_default and role != "title":
        for lay in layouts:
            if _layout_has_dedicated_visual_slot(lay) and any(
                k in lay.name.lower() for k in ("two content", "comparison", "两栏", "对比", "content with caption", "picture")
            ):
                return lay

    if requested_layout:
        req_low = requested_layout.strip().lower()
        for lay in layouts:
            if lay.name.strip().lower() == req_low:
                return lay
        for lay in layouts:
            if req_low in lay.name.strip().lower():
                return lay

    if role == "title":
        for lay in layouts:
            if any(k in lay.name.lower() for k in ("title slide", "封面", "标题幻灯片", "cover")):
                return lay
        return layouts[0]

    if has_visual:
        for lay in layouts:
            if _layout_has_dedicated_visual_slot(lay):
                return lay

    for lay in layouts:
        if any(k in lay.name.lower() for k in ("title and content", "标题和内容", "content", "正文")):
            return lay

    return layouts[min(1, len(layouts) - 1)]


def _ph_accepts_text(ph: Any) -> bool:
    pt = str(ph.placeholder_format.type)
    if any(k in pt for k in VISUAL_ONLY_TOKENS) or any(k in pt for k in META_PH_TOKENS):
        return False
    return True


def _ph_accepts_visual(ph: Any, kind: str = "any") -> bool:
    pt = str(ph.placeholder_format.type)
    if any(k in pt for k in META_PH_TOKENS) or "SUBTITLE" in pt:
        return False
    if kind == "figure":
        return any(k in pt for k in PICTURE_ONLY_TOKENS + OBJECT_FLEX_TOKENS)
    if kind == "table":
        return any(k in pt for k in TABLE_ONLY_TOKENS + OBJECT_FLEX_TOKENS)
    return any(k in pt for k in VISUAL_ONLY_TOKENS + OBJECT_FLEX_TOKENS)


def _assign_slide_placeholders(
    slide: Any,
    need_body: bool,
    need_figure: bool,
    need_table: bool,
    explicit_body_idx: int | None = None,
    explicit_vis_idx: int | None = None,
    explicit_fig_idx: int | None = None,
    explicit_tbl_idx: int | None = None,
) -> dict[str, Any]:
    """Assign distinct, type-compatible placeholders for body text, figure, and table."""
    title_id = slide.shapes.title.shape_id if slide.shapes.title is not None else -1
    by_idx: dict[int, Any] = {}
    candidates: list[Any] = []

    for ph in slide.placeholders:
        if ph.shape_id == title_id:
            continue
        p_idx = int(ph.placeholder_format.idx)
        p_type = str(ph.placeholder_format.type)
        if any(k in p_type for k in META_PH_TOKENS):
            continue
        by_idx[p_idx] = ph
        candidates.append(ph)

    candidates.sort(key=lambda s: (int(s.left), int(s.top)))
    used_ids: set[int] = set()

    body_ph = None
    fig_ph = None
    tbl_ph = None

    # 1. Explicit slot bindings with strict type & distinctness validation
    if explicit_body_idx is not None:
        cand = by_idx.get(int(explicit_body_idx))
        if cand is None:
            raise ValueError(f"body_placeholder_idx={explicit_body_idx} not found on layout '{slide.slide_layout.name}'.")
        if not _ph_accepts_text(cand):
            raise ValueError(
                f"body_placeholder_idx={explicit_body_idx} has incompatible visual type {cand.placeholder_format.type}."
            )
        body_ph = cand
        used_ids.add(cand.shape_id)

    eff_fig_idx = explicit_fig_idx if explicit_fig_idx is not None else (explicit_vis_idx if need_figure else None)
    if eff_fig_idx is not None:
        cand = by_idx.get(int(eff_fig_idx))
        if cand is None:
            raise ValueError(f"figure/visual_placeholder_idx={eff_fig_idx} not found on layout '{slide.slide_layout.name}'.")
        if cand.shape_id in used_ids:
            raise ValueError(f"Placeholder idx={eff_fig_idx} cannot be bound to both body and figure slots.")
        if not _ph_accepts_visual(cand, "figure"):
            raise ValueError(
                f"figure/visual_placeholder_idx={eff_fig_idx} has incompatible type {cand.placeholder_format.type}."
            )
        fig_ph = cand
        used_ids.add(cand.shape_id)

    eff_tbl_idx = explicit_tbl_idx if explicit_tbl_idx is not None else (
        explicit_vis_idx if (need_table and not need_figure) else None
    )
    if eff_tbl_idx is not None:
        cand = by_idx.get(int(eff_tbl_idx))
        if cand is None:
            raise ValueError(f"table/visual_placeholder_idx={eff_tbl_idx} not found on layout '{slide.slide_layout.name}'.")
        if cand.shape_id in used_ids:
            raise ValueError(f"Placeholder idx={eff_tbl_idx} cannot be shared across distinct content slots.")
        if not _ph_accepts_visual(cand, "table"):
            raise ValueError(
                f"table/visual_placeholder_idx={eff_tbl_idx} has incompatible type {cand.placeholder_format.type}."
            )
        tbl_ph = cand
        used_ids.add(cand.shape_id)

    # 2. Automatic typed slot assignment (dedicated PICTURE/TABLE slots first, then BODY/OBJECT slots!)
    if need_figure and fig_ph is None:
        pic_Dedicated = [p for p in candidates if p.shape_id not in used_ids and any(k in str(p.placeholder_format.type) for k in PICTURE_ONLY_TOKENS)]
        if pic_Dedicated:
            fig_ph = pic_Dedicated[0]
            used_ids.add(fig_ph.shape_id)

    if need_table and tbl_ph is None:
        tbl_dedicated = [p for p in candidates if p.shape_id not in used_ids and any(k in str(p.placeholder_format.type) for k in TABLE_ONLY_TOKENS)]
        if tbl_dedicated:
            tbl_ph = tbl_dedicated[0]
            used_ids.add(tbl_ph.shape_id)

    if need_body and body_ph is None:
        text_only = [p for p in candidates if p.shape_id not in used_ids and any(k in str(p.placeholder_format.type) for k in TEXT_ONLY_TOKENS)]
        flex_text = [p for p in candidates if p.shape_id not in used_ids and _ph_accepts_text(p)]
        chosen_list = text_only if text_only else flex_text
        if chosen_list:
            body_ph = chosen_list[0]
            used_ids.add(body_ph.shape_id)

    if need_figure and fig_ph is None:
        flex_fig = [p for p in candidates if p.shape_id not in used_ids and _ph_accepts_visual(p, "figure")]
        if flex_fig:
            fig_ph = flex_fig[0]
            used_ids.add(fig_ph.shape_id)

    if need_table and tbl_ph is None:
        flex_tbl = [p for p in candidates if p.shape_id not in used_ids and _ph_accepts_visual(p, "table")]
        if flex_tbl:
            tbl_ph = flex_tbl[0]
            used_ids.add(tbl_ph.shape_id)

    unused = [p for p in candidates if p.shape_id not in used_ids]
    return {
        "body_ph": body_ph,
        "fig_ph": fig_ph,
        "tbl_ph": tbl_ph,
        "unused_phs": unused,
    }


def _find_body_and_visual_placeholders(
    slide: Any,
    explicit_body_idx: int | None = None,
    explicit_vis_idx: int | None = None,
) -> tuple[Any | None, Any | None]:
    """Backward-compatible wrapper returning distinct `(body_ph, vis_ph)`."""
    res = _assign_slide_placeholders(
        slide,
        need_body=True,
        need_figure=True,
        need_table=False,
        explicit_body_idx=explicit_body_idx,
        explicit_vis_idx=explicit_vis_idx,
    )
    return res["body_ph"], res["fig_ph"]


def _inspect_inherited_footer_state(slide: Any, h_pt: float) -> dict[str, Any]:
    """Check slide, layout, and master for `<p:hf>`, `FOOTER`, and `SLIDE_NUMBER` geometry & inheritance."""
    ns_p = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
    show_master_sp = slide._element.get("showMasterSp", "1") not in {"0", "false"}
    layout = slide.slide_layout
    layout_show_master = True
    if layout is not None:
        layout_show_master = layout._element.get("showMasterSp", "1") not in {"0", "false"}

    has_inherited_footer = False
    has_inherited_slidenum = False
    reserved_bottom_top_pt = h_pt * 0.915

    containers: list[Any] = []
    if show_master_sp and layout is not None:
        containers.append(layout)
        if layout_show_master and layout.slide_master is not None:
            containers.append(layout.slide_master)

    for cont in containers:
        hf = cont._element.find(f"{ns_p}hf")
        if hf is not None:
            if hf.get("ftr") not in {"0", "false", None}:
                has_inherited_footer = True
            if hf.get("sldNum") not in {"0", "false", None}:
                has_inherited_slidenum = True
        for shp in cont.shapes:
            xml_str = shp._element.xml
            st = emu_to_pt(shp.top) if shp.top is not None else h_pt
            is_ftr_ph = shp.is_placeholder and "FOOTER" in str(shp.placeholder_format.type)
            is_num_ph = shp.is_placeholder and "SLIDE_NUMBER" in str(shp.placeholder_format.type)
            has_slidenum_fld = 'type="slidenum"' in xml_str
            if is_num_ph or has_slidenum_fld:
                if not shp.is_placeholder or has_slidenum_fld:
                    has_inherited_slidenum = True
                if st >= h_pt * 0.82:
                    reserved_bottom_top_pt = min(reserved_bottom_top_pt, st - 4.0)
            if is_ftr_ph or (not shp.is_placeholder and st >= h_pt * 0.88 and shp.has_text_frame and shp.text_frame.text.strip()):
                if not shp.is_placeholder:
                    has_inherited_footer = True
                if st >= h_pt * 0.82:
                    reserved_bottom_top_pt = min(reserved_bottom_top_pt, st - 4.0)

    for ph in slide.placeholders:
        pt = str(ph.placeholder_format.type)
        if any(k in pt for k in ("FOOTER", "SLIDE_NUMBER", "DATE")) and ph.top is not None:
            st = emu_to_pt(ph.top)
            if st >= h_pt * 0.82:
                reserved_bottom_top_pt = min(reserved_bottom_top_pt, st - 4.0)

    return {
        "has_inherited_footer": has_inherited_footer,
        "has_inherited_slidenum": has_inherited_slidenum,
        "content_bottom_pt": max(h_pt * 0.78, min(h_pt * 0.91, reserved_bottom_top_pt)),
    }


def place_aspect_locked_figure(
    slide: Any,
    fig_spec: dict[str, Any],
    box_left_pt: float,
    box_top_pt: float,
    box_width_pt: float,
    box_height_pt: float,
    base_dir: Path,
    font_name: str | None = None,
    allow_missing_placeholder: bool = True,
    slide_number: int = 1,
) -> dict[str, Any]:
    """Insert an image inside `(box_left_pt, box_top_pt, box_width_pt, box_height_pt)` with measured caption fit."""
    img_rel = fig_spec.get("image_path") or fig_spec.get("output_path") or fig_spec.get("path")
    img_path = (Path(str(img_rel)) if Path(str(img_rel)).is_absolute() else (base_dir / str(img_rel)).resolve()) if img_rel else None
    if img_path is None or not img_path.is_file():
        err_msg = f"Figure asset missing or unresolved for '{fig_spec.get('figure_id', 'unknown')}': {img_rel}"
        if not allow_missing_placeholder:
            raise FileNotFoundError(err_msg)
        diag_box = slide.shapes.add_textbox(
            pt_to_emu(box_left_pt),
            pt_to_emu(box_top_pt),
            pt_to_emu(max(24.0, box_width_pt)),
            pt_to_emu(max(24.0, box_height_pt)),
        )
        p = diag_box.text_frame.paragraphs[0]
        p.alignment = PP_ALIGN.CENTER
        write_formatted_runs(
            p,
            f"[MISSING FIGURE: {fig_spec.get('figure_id', 'asset')}]",
            font_size_pt=14.0,
            font_name=font_name,
            rgb_color=RGBColor(0xB9, 0x1C, 0x1C),
            base_bold=True,
        )
        return {"missing_figure_error": err_msg, "fit_errors": []}

    with Image.open(img_path) as im:
        nat_w, nat_h = im.size

    caption_raw = str(fig_spec.get("caption") or "").strip()
    citation_raw = str(fig_spec.get("source_citation") or "").strip()
    full_caption = caption_raw
    if citation_raw and citation_raw not in full_caption:
        full_caption = f"{caption_raw} [{citation_raw}]".strip()

    fit_errors: list[dict[str, Any]] = []
    caption_h_pt = 0.0
    cap_font_pt = 11.0
    if full_caption:
        _, ideal_cap_h = measure_text_height_pt(
            [full_caption], box_width_pt, 11.0, line_spacing=1.24, para_gap_pt=0, horiz_margin_pt=6.0, vert_margin_pt=4.0
        )
        max_cap_budget = min(54.0, box_height_pt * 0.30)
        caption_h_pt = max(20.0, min(max_cap_budget, ideal_cap_h + 2.0))
        cap_font_pt, cap_fits, cap_excess = choose_fitting_font_pt(
            [full_caption],
            box_width_pt,
            caption_h_pt,
            preferred_pt=11.0,
            floor_pt=MIN_CAPTION_PT,
            line_spacing=1.22,
            para_gap_pt=0,
            horiz_margin_pt=6.0,
            vert_margin_pt=4.0,
        )
        if not cap_fits:
            fit_errors.append({
                "slide": slide_number,
                "element": "figure_caption",
                "floor_pt": MIN_CAPTION_PT,
                "excess_height_pt": cap_excess,
                "detail": f"Slide {slide_number} figure caption overflows allocated {caption_h_pt:.1f}pt box by {cap_excess:.1f}pt at {MIN_CAPTION_PT}pt floor.",
            })

    gap_pt = 4.0 if full_caption else 0.0
    avail_h_pt = max(12.0, box_height_pt - caption_h_pt - gap_pt)
    avail_w_pt = max(12.0, box_width_pt)

    img_ar = nat_w / max(nat_h, 1.0)
    box_ar = avail_w_pt / avail_h_pt
    if img_ar >= box_ar:
        placed_w_pt = avail_w_pt
        placed_h_pt = avail_w_pt / img_ar
    else:
        placed_h_pt = avail_h_pt
        placed_w_pt = avail_h_pt * img_ar

    placed_left_pt = box_left_pt + (avail_w_pt - placed_w_pt) / 2.0
    placed_top_pt = box_top_pt + (avail_h_pt - placed_h_pt) / 2.0

    pic = slide.shapes.add_picture(
        str(img_path),
        pt_to_emu(placed_left_pt),
        pt_to_emu(placed_top_pt),
        width=pt_to_emu(placed_w_pt),
        height=pt_to_emu(placed_h_pt),
    )

    if full_caption:
        cap_top_pt = min(box_top_pt + box_height_pt - caption_h_pt, placed_top_pt + placed_h_pt + 3.0)
        cap_box = slide.shapes.add_textbox(
            pt_to_emu(box_left_pt),
            pt_to_emu(cap_top_pt),
            pt_to_emu(box_width_pt),
            pt_to_emu(caption_h_pt),
        )
        tf = cap_box.text_frame
        tf.word_wrap = True
        tf.margin_left = Pt(3)
        tf.margin_right = Pt(3)
        tf.margin_top = Pt(2)
        tf.margin_bottom = Pt(2)
        p = tf.paragraphs[0]
        p.alignment = PP_ALIGN.CENTER
        write_formatted_runs(p, full_caption, font_size_pt=cap_font_pt, font_name=font_name, rgb_color=RGBColor(0x47, 0x55, 0x69))

    return {
        "shape_id": pic.shape_id,
        "image_path": str(img_path),
        "native_px": [nat_w, nat_h],
        "placed_pt": [round(placed_left_pt, 2), round(placed_top_pt, 2), round(placed_w_pt, 2), round(placed_h_pt, 2)],
        "fit_errors": fit_errors,
    }


def measure_native_table_fit(tbl_shape: Any, slide_number: int = 1, floor_pt: float = MIN_TABLE_PT) -> list[dict[str, Any]]:
    """Measure every cell (accounting for horizontal/vertical merge spans and margins) against rendered cell height."""
    tbl = tbl_shape.table
    col_ws = [emu_to_pt(c.width) for c in tbl.columns]
    row_hs = [emu_to_pt(r.height) for r in tbl.rows]
    fit_errors: list[dict[str, Any]] = []

    for r_i, row in enumerate(tbl.rows):
        for c_i, cell in enumerate(row.cells):
            if getattr(cell, "is_spanned", False):
                continue
            txt = cell.text.strip()
            if not txt:
                continue
            sw = max(1, int(getattr(cell, "span_width", 1) or 1))
            sh = max(1, int(getattr(cell, "span_height", 1) or 1))
            eff_w = sum(col_ws[c_i : min(len(col_ws), c_i + sw)])
            eff_h = sum(row_hs[r_i : min(len(row_hs), r_i + sh)])

            tf = cell.text_frame
            ml = emu_to_pt(tf.margin_left) if tf.margin_left is not None else 5.0
            mr = emu_to_pt(tf.margin_right) if tf.margin_right is not None else 5.0
            mt = emu_to_pt(tf.margin_top) if tf.margin_top is not None else 3.0
            mb = emu_to_pt(tf.margin_bottom) if tf.margin_bottom is not None else 3.0

            obs_pt = floor_pt
            for p in tf.paragraphs:
                for r in p.runs:
                    if r.text.strip() and r.font.size is not None:
                        obs_pt = max(obs_pt, emu_to_pt(r.font.size))

            paras = [p.text.strip() for p in tf.paragraphs if p.text.strip()]
            _, needed_h = measure_text_height_pt(
                paras,
                eff_w,
                max(floor_pt, obs_pt),
                line_spacing=1.24,
                para_gap_pt=2.0,
                horiz_margin_pt=ml + mr + 2.0,
                vert_margin_pt=mt + mb + 2.0,
            )
            if needed_h > eff_h + 2.5:
                excess = round(needed_h - eff_h, 2)
                fit_errors.append({
                    "slide": slide_number,
                    "element": f"table_cell[{r_i},{c_i}]",
                    "shape_id": tbl_shape.shape_id,
                    "cell": [r_i, c_i],
                    "span": [sh, sw],
                    "font_pt": round(max(floor_pt, obs_pt), 1),
                    "needed_height_pt": needed_h,
                    "available_height_pt": round(eff_h, 2),
                    "excess_height_pt": excess,
                    "detail": f"Slide {slide_number} table cell ({r_i},{c_i}) requires {needed_h:.1f}pt height (width={eff_w:.1f}pt @ {max(floor_pt, obs_pt):.1f}pt) but cell height is {eff_h:.1f}pt (excess {excess:.1f}pt).",
                })
    return fit_errors


def place_academic_table(
    slide: Any,
    table_spec: dict[str, Any],
    box_left_pt: float,
    box_top_pt: float,
    box_width_pt: float,
    box_height_pt: float,
    font_name: str | None = None,
    slide_number: int = 1,
) -> dict[str, Any]:
    """Insert an editable native PowerPoint table with measured cell fit and optional merge spans."""
    headers = [str(h) for h in (table_spec.get("headers") or [])]
    rows = [[str(c) for c in r] for r in (table_spec.get("rows") or [])]
    if not headers and rows:
        headers = rows[0]
        rows = rows[1:]
    if not headers:
        raise ValueError("Table spec requires non-empty 'headers' or 'rows'.")

    n_cols = len(headers)
    n_rows = 1 + len(rows)
    caption = str(table_spec.get("caption") or "").strip()
    citation = str(table_spec.get("source_citation") or "").strip()
    full_cap = f"{caption} [{citation}]".strip() if (citation and citation not in caption) else caption
    cap_h_pt = 24.0 if full_cap else 0.0

    avail_for_tbl = max(24.0, box_height_pt - cap_h_pt - (4.0 if full_cap else 0.0))
    all_matrix = [headers] + rows
    col_w_pt = box_width_pt / max(1, n_cols)

    # Choose largest font in [14.0 .. MIN_TABLE_PT] whose total wrapped row demand fits `avail_for_tbl`
    chosen_pt = 14.0 if (n_rows <= 6 and n_cols <= 5) else 12.5
    chosen_row_heights: list[float] = []
    cur_try_pt = chosen_pt
    while cur_try_pt >= MIN_TABLE_PT - 1e-6:
        r_demands = []
        for r_vals in all_matrix:
            max_r_h = 22.0
            for ci in range(n_cols):
                txt = r_vals[ci] if ci < len(r_vals) else ""
                if txt.strip():
                    _, nh = measure_text_height_pt(
                        [txt], col_w_pt, cur_try_pt, line_spacing=1.24, para_gap_pt=0, horiz_margin_pt=12.0, vert_margin_pt=8.0
                    )
                    max_r_h = max(max_r_h, nh)
            r_demands.append(max_r_h)
        if sum(r_demands) <= avail_for_tbl or abs(cur_try_pt - MIN_TABLE_PT) < 1e-6:
            chosen_pt = round(max(MIN_TABLE_PT, cur_try_pt), 1)
            chosen_row_heights = r_demands
            break
        cur_try_pt -= 0.5

    total_demand = sum(chosen_row_heights) if chosen_row_heights else (n_rows * 26.0)
    tbl_h_pt = min(avail_for_tbl, max(32.0, total_demand))
    tbl_shape = slide.shapes.add_table(
        n_rows,
        n_cols,
        pt_to_emu(box_left_pt),
        pt_to_emu(box_top_pt),
        pt_to_emu(box_width_pt),
        pt_to_emu(tbl_h_pt),
    )
    tbl = tbl_shape.table

    # Distribute row heights proportionally to demand within `tbl_h_pt`
    if chosen_row_heights and total_demand > 0:
        scale_r = tbl_h_pt / total_demand
        for r_idx, r_dem in enumerate(chosen_row_heights):
            tbl.rows[r_idx].height = pt_to_emu(max(14.0, r_dem * scale_r))

    # Apply explicit merge specs if declared: `merges: [{"start_row": r0, "start_col": c0, "end_row": r1, "end_col": c1}]`
    for m_spec in table_spec.get("merges") or []:
        if isinstance(m_spec, dict):
            r0, c0 = int(m_spec["start_row"]), int(m_spec["start_col"])
            r1, c1 = int(m_spec["end_row"]), int(m_spec["end_col"])
            if 0 <= r0 <= r1 < n_rows and 0 <= c0 <= c1 < n_cols and (r0 != r1 or c0 != c1):
                tbl.cell(r0, c0).merge(tbl.cell(r1, c1))

    for r_idx, row_vals in enumerate(all_matrix):
        for c_idx in range(n_cols):
            cell = tbl.cell(r_idx, c_idx)
            if getattr(cell, "is_spanned", False):
                continue
            val = row_vals[c_idx] if c_idx < len(row_vals) else ""
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            tf = cell.text_frame
            tf.word_wrap = True
            tf.margin_left = Pt(5)
            tf.margin_right = Pt(5)
            tf.margin_top = Pt(3)
            tf.margin_bottom = Pt(3)
            p = tf.paragraphs[0]
            is_num = bool(re.match(r"^[+-]?\d", val.strip())) and c_idx > 0
            p.alignment = PP_ALIGN.RIGHT if (is_num and r_idx > 0) else (PP_ALIGN.CENTER if c_idx > 0 else PP_ALIGN.LEFT)

            if r_idx == 0:
                cell.fill.solid()
                cell.fill.fore_color.rgb = RGBColor(0x0F, 0x29, 0x42)
                write_formatted_runs(
                    p,
                    val,
                    font_size_pt=chosen_pt,
                    font_name=font_name,
                    rgb_color=RGBColor(0xFF, 0xFF, 0xFF),
                    base_bold=True,
                )
            else:
                cell.fill.solid()
                cell.fill.fore_color.rgb = RGBColor(0xF8, 0xFA, 0xFC) if (r_idx % 2 == 1) else RGBColor(0xFF, 0xFF, 0xFF)
                write_formatted_runs(
                    p,
                    val,
                    font_size_pt=chosen_pt,
                    font_name=font_name,
                    rgb_color=RGBColor(0x0F, 0x17, 0x2A),
                )

    fit_errors = measure_native_table_fit(tbl_shape, slide_number=slide_number, floor_pt=MIN_TABLE_PT)

    if full_cap:
        cap_box = slide.shapes.add_textbox(
            pt_to_emu(box_left_pt),
            pt_to_emu(box_top_pt + tbl_h_pt + 3.0),
            pt_to_emu(box_width_pt),
            pt_to_emu(cap_h_pt),
        )
        tf_c = cap_box.text_frame
        tf_c.word_wrap = True
        p = tf_c.paragraphs[0]
        p.alignment = PP_ALIGN.CENTER
        cap_pt, cap_ok, cap_ex = choose_fitting_font_pt([full_cap], box_width_pt, cap_h_pt, 11.0, MIN_CAPTION_PT, 1.2, 0)
        if not cap_ok:
            fit_errors.append({
                "slide": slide_number,
                "element": "table_caption",
                "floor_pt": MIN_CAPTION_PT,
                "excess_height_pt": cap_ex,
                "detail": f"Slide {slide_number} table caption overflows {cap_h_pt:.1f}pt box by {cap_ex:.1f}pt.",
            })
        write_formatted_runs(p, full_cap, font_size_pt=cap_pt, font_name=font_name, rgb_color=RGBColor(0x47, 0x55, 0x69))

    return {"shape_id": tbl_shape.shape_id, "rows": n_rows, "cols": n_cols, "font_pt": chosen_pt, "fit_errors": fit_errors}


def _box_from_shape(shp: Any, max_bottom_pt: float | None = None) -> tuple[float, float, float, float]:
    l_pt = emu_to_pt(shp.left)
    t_pt = emu_to_pt(shp.top)
    w_pt = emu_to_pt(shp.width)
    h_pt = emu_to_pt(shp.height)
    if max_bottom_pt is not None and (t_pt + h_pt) > max_bottom_pt:
        h_pt = max(24.0, max_bottom_pt - t_pt)
    return (l_pt, t_pt, w_pt, h_pt)


def _set_shape_box_pt(shp: Any, l_pt: float, t_pt: float, w_pt: float, h_pt: float) -> None:
    """Materialize all 4 dimensions together so python-pptx never half-initializes `<a:xfrm>` to zeros."""
    el, et, ew, eh = pt_to_emu(l_pt), pt_to_emu(t_pt), pt_to_emu(w_pt), pt_to_emu(h_pt)
    shp.left = el
    shp.top = et
    shp.width = ew
    shp.height = eh


def populate_slide_from_spec(
    prs: Presentation,
    slide: Any,
    s_spec: dict[str, Any],
    slide_number: int,
    total_slides: int,
    footer_text: str,
    base_dir: Path,
    using_custom_template: bool,
    default_font_name: str | None,
) -> dict[str, Any]:
    """Populate a `slide` using validated typed placeholders, inherited-footer awareness, and positive fit checks."""
    w_pt = emu_to_pt(prs.slide_width)
    h_pt = emu_to_pt(prs.slide_height)
    role = str(s_spec.get("narrative_role", "content"))
    title_str = str(s_spec.get("title", "")).strip()
    subtitle_str = str(s_spec.get("subtitle") or "").strip()
    bullets_raw = list(s_spec.get("bullets") or [])
    fig_spec = s_spec.get("figure") if isinstance(s_spec.get("figure"), dict) else None
    tbl_spec = s_spec.get("table") if isinstance(s_spec.get("table"), dict) else None
    has_visual = (fig_spec is not None) or (tbl_spec is not None)

    font_for_custom = None if using_custom_template else default_font_name
    title_rgb = None if using_custom_template else RGBColor(0x0F, 0x29, 0x42)
    body_rgb = None if using_custom_template else RGBColor(0x1E, 0x29, 0x3B)

    footer_state = _inspect_inherited_footer_state(slide, h_pt)
    content_bottom_pt = footer_state["content_bottom_pt"]
    fit_errors: list[dict[str, Any]] = []

    # 1. Populate Title with positive fit verification
    title_shape = slide.shapes.title
    if title_shape is None:
        title_shape = slide.shapes.add_textbox(
            pt_to_emu(w_pt * 0.05),
            pt_to_emu(h_pt * 0.04),
            pt_to_emu(w_pt * 0.90),
            pt_to_emu(h_pt * 0.14),
        )
    t_tf = title_shape.text_frame
    t_tf.word_wrap = True
    pref_title_pt = 32.0 if role == "title" else 24.0
    fit_title_pt, title_fits, title_excess = choose_fitting_font_pt(
        [title_str],
        emu_to_pt(title_shape.width),
        emu_to_pt(title_shape.height),
        pref_title_pt,
        MIN_TITLE_PT,
        line_spacing=1.22,
        para_gap_pt=0,
        horiz_margin_pt=12.0,
        vert_margin_pt=6.0,
    )
    if not title_fits and title_str:
        fit_errors.append({
            "slide": slide_number,
            "element": "title",
            "floor_pt": MIN_TITLE_PT,
            "excess_height_pt": title_excess,
            "detail": f"Slide {slide_number} title overflows title placeholder ({emu_to_pt(title_shape.height):.1f}pt) by {title_excess:.1f}pt at {MIN_TITLE_PT}pt floor.",
        })
    write_formatted_runs(
        t_tf.paragraphs[0],
        title_str,
        font_size_pt=(None if (using_custom_template and fit_title_pt >= pref_title_pt and title_shape.is_placeholder) else fit_title_pt),
        font_name=font_for_custom,
        rgb_color=title_rgb,
        base_bold=(not using_custom_template),
    )

    visual_meta: dict[str, Any] | None = None

    # 2. Title Slide Handling (also supports cover visuals/tables if specified!)
    if role == "title":
        sub_lines = [ln for ln in [subtitle_str] + [str(b) for b in bullets_raw] if str(ln).strip()]
        slots = _assign_slide_placeholders(
            slide,
            need_body=bool(sub_lines),
            need_figure=(fig_spec is not None),
            need_table=(tbl_spec is not None),
            explicit_body_idx=s_spec.get("body_placeholder_idx"),
            explicit_vis_idx=s_spec.get("visual_placeholder_idx"),
            explicit_fig_idx=s_spec.get("figure_placeholder_idx"),
            explicit_tbl_idx=s_spec.get("table_placeholder_idx"),
        )
        for uph in slots["unused_phs"]:
            uph._element.getparent().remove(uph._element)

        body_ph = slots["body_ph"]
        if body_ph is not None and sub_lines:
            btf = body_ph.text_frame
            btf.word_wrap = True
            sub_pt, sub_ok, sub_ex = choose_fitting_font_pt(
                sub_lines, emu_to_pt(body_ph.width), emu_to_pt(body_ph.height), 18.0, MIN_BODY_PT, 1.28, 6.0
            )
            if not sub_ok:
                fit_errors.append({
                    "slide": slide_number,
                    "element": "subtitle",
                    "floor_pt": MIN_BODY_PT,
                    "excess_height_pt": sub_ex,
                    "detail": f"Slide {slide_number} subtitle overflows placeholder by {sub_ex:.1f}pt.",
                })
            for idx, ln in enumerate(sub_lines):
                p = btf.paragraphs[0] if idx == 0 else btf.add_paragraph()
                p.space_after = Pt(6)
                write_formatted_runs(
                    p,
                    ln,
                    font_size_pt=sub_pt if idx == 0 else max(MIN_BODY_PT, sub_pt - 2.0),
                    font_name=font_for_custom,
                    rgb_color=None if using_custom_template else RGBColor(0x33, 0x41, 0x55),
                )
        elif sub_lines:
            sub_h = h_pt * (0.18 if has_visual else 0.26)
            sbox = slide.shapes.add_textbox(
                pt_to_emu(w_pt * 0.08),
                pt_to_emu(max(emu_to_pt(title_shape.top + title_shape.height) + 10.0, h_pt * 0.42)),
                pt_to_emu(w_pt * 0.84),
                pt_to_emu(sub_h),
            )
            stf = sbox.text_frame
            stf.word_wrap = True
            for idx, ln in enumerate(sub_lines):
                p = stf.paragraphs[0] if idx == 0 else stf.add_paragraph()
                p.alignment = PP_ALIGN.CENTER
                write_formatted_runs(p, ln, font_size_pt=17.0 if idx == 0 else 14.5, font_name=default_font_name)

        if has_visual:
            fig_ph = slots["fig_ph"]
            tbl_ph = slots["tbl_ph"]
            default_cov_box = (w_pt * 0.15, h_pt * 0.60, w_pt * 0.70, max(80.0, content_bottom_pt - h_pt * 0.60))
            if fig_spec is not None:
                fbox = _box_from_shape(fig_ph, content_bottom_pt) if fig_ph is not None else default_cov_box
                if fig_ph is not None:
                    fig_ph._element.getparent().remove(fig_ph._element)
                f_res = place_aspect_locked_figure(slide, fig_spec, *fbox, base_dir, font_name=font_for_custom, slide_number=slide_number)
                fit_errors.extend(f_res.get("fit_errors", []))
                visual_meta = f_res
            if tbl_spec is not None:
                tbox = _box_from_shape(tbl_ph, content_bottom_pt) if tbl_ph is not None else default_cov_box
                if tbl_ph is not None:
                    tbl_ph._element.getparent().remove(tbl_ph._element)
                t_res = place_academic_table(slide, tbl_spec, *tbox, font_name=font_for_custom, slide_number=slide_number)
                fit_errors.extend(t_res.get("fit_errors", []))
                visual_meta = {"figure": visual_meta, "table": t_res} if visual_meta else t_res
    else:
        # 3. Content Slide Handling (Typed Slot Assignment for Body + Figure + Table)
        slots = _assign_slide_placeholders(
            slide,
            need_body=bool(bullets_raw),
            need_figure=(fig_spec is not None),
            need_table=(tbl_spec is not None),
            explicit_body_idx=s_spec.get("body_placeholder_idx"),
            explicit_vis_idx=s_spec.get("visual_placeholder_idx"),
            explicit_fig_idx=s_spec.get("figure_placeholder_idx"),
            explicit_tbl_idx=s_spec.get("table_placeholder_idx"),
        )
        for uph in slots["unused_phs"]:
            uph._element.getparent().remove(uph._element)

        body_ph = slots["body_ph"]
        fig_ph = slots["fig_ph"]
        tbl_ph = slots["tbl_ph"]

        content_top_pt = max(emu_to_pt(title_shape.top + title_shape.height) + 10.0, h_pt * 0.19)
        content_h_pt = max(120.0, content_bottom_pt - content_top_pt)
        margin_x_pt = w_pt * 0.05
        usable_w_pt = w_pt * 0.90

        fig_box: tuple[float, float, float, float] | None = None
        tbl_box: tuple[float, float, float, float] | None = None

        if fig_ph is not None:
            fig_box = _box_from_shape(fig_ph, content_bottom_pt)
            fig_ph._element.getparent().remove(fig_ph._element)
        if tbl_ph is not None:
            tbl_box = _box_from_shape(tbl_ph, content_bottom_pt)
            tbl_ph._element.getparent().remove(tbl_ph._element)

        if bullets_raw and has_visual:
            # Check if we still lack a visual box because the layout only had ONE body placeholder
            need_shared_vis = (fig_spec is not None and fig_box is None) or (tbl_spec is not None and tbl_box is None)
            if need_shared_vis:
                if fig_box is not None and tbl_spec is not None and tbl_box is None:
                    # Stack figure & table inside the single dedicated visual slot
                    vx, vy, vw, vh = fig_box
                    fig_h = vh * 0.54
                    gap_h = vh * 0.04
                    fig_box = (vx, vy, vw, fig_h)
                    tbl_box = (vx, vy + fig_h + gap_h, vw, vh - fig_h - gap_h)
                elif tbl_box is not None and fig_spec is not None and fig_box is None:
                    vx, vy, vw, vh = tbl_box
                    fig_h = vh * 0.54
                    gap_h = vh * 0.04
                    fig_box = (vx, vy, vw, fig_h)
                    tbl_box = (vx, vy + fig_h + gap_h, vw, vh - fig_h - gap_h)
                elif body_ph is not None:
                    orig_left = emu_to_pt(body_ph.left)
                    orig_top = max(content_top_pt, emu_to_pt(body_ph.top))
                    orig_w = min(emu_to_pt(body_ph.width), (w_pt * 0.95) - orig_left)
                    orig_h = max(80.0, min(content_bottom_pt - orig_top, emu_to_pt(body_ph.height)))
                    # Favor dominant evidence panel (52% visual / 4% gutter / 44% text)
                    left_w = orig_w * 0.44
                    gutter = orig_w * 0.04
                    right_w = orig_w * 0.52
                    body_ph.left = pt_to_emu(orig_left)
                    body_ph.top = pt_to_emu(orig_top)
                    body_ph.width = pt_to_emu(left_w)
                    body_ph.height = pt_to_emu(orig_h)
                    shared_box = (orig_left + left_w + gutter, orig_top, right_w, orig_h)
                    if fig_spec is not None and tbl_spec is not None:
                        fh = orig_h * 0.54
                        gh = orig_h * 0.04
                        fig_box = (shared_box[0], shared_box[1], shared_box[2], fh)
                        tbl_box = (shared_box[0], shared_box[1] + fh + gh, shared_box[2], orig_h - fh - gh)
                    elif fig_spec is not None:
                        fig_box = shared_box
                    else:
                        tbl_box = shared_box
                else:
                    left_w = usable_w_pt * 0.44
                    gutter = usable_w_pt * 0.04
                    right_w = usable_w_pt * 0.52
                    body_ph = slide.shapes.add_textbox(
                        pt_to_emu(margin_x_pt),
                        pt_to_emu(content_top_pt),
                        pt_to_emu(left_w),
                        pt_to_emu(content_h_pt),
                    )
                    shared_box = (margin_x_pt + left_w + gutter, content_top_pt, right_w, content_h_pt)
                    if fig_spec is not None and tbl_spec is not None:
                        fh = content_h_pt * 0.54
                        gh = content_h_pt * 0.04
                        fig_box = (shared_box[0], shared_box[1], shared_box[2], fh)
                        tbl_box = (shared_box[0], shared_box[1] + fh + gh, shared_box[2], content_h_pt - fh - gh)
                    elif fig_spec is not None:
                        fig_box = shared_box
                    else:
                        tbl_box = shared_box
            else:
                if body_ph is None:
                    # Layout had dedicated visual placeholder(s) but no body placeholder: place body in complementary column
                    ref_vis = fig_box or tbl_box
                    assert ref_vis is not None
                    if ref_vis[0] > w_pt * 0.35:
                        bx = margin_x_pt
                        bw = max(120.0, ref_vis[0] - margin_x_pt - w_pt * 0.03)
                    else:
                        bx = ref_vis[0] + ref_vis[2] + w_pt * 0.03
                        bw = max(120.0, w_pt * 0.95 - bx)
                    body_ph = slide.shapes.add_textbox(
                        pt_to_emu(bx),
                        pt_to_emu(content_top_pt),
                        pt_to_emu(bw),
                        pt_to_emu(content_h_pt),
                    )
                else:
                    bl, bt, bw, bh = _box_from_shape(body_ph)
                    if bt + bh > content_bottom_pt:
                        _set_shape_box_pt(body_ph, bl, bt, bw, max(60.0, content_bottom_pt - bt))

        elif has_visual and not bullets_raw:
            # Visual-only slide: PRESERVE native picture/table placeholder geometry when layout provided one!
            if body_ph is not None:
                body_ph._element.getparent().remove(body_ph._element)
                body_ph = None
            default_full_vis = (margin_x_pt + usable_w_pt * 0.04, content_top_pt, usable_w_pt * 0.92, content_h_pt)
            if fig_spec is not None and tbl_spec is not None:
                if fig_box is None and tbl_box is None:
                    vx, vy, vw, vh = default_full_vis
                    fig_box = (vx, vy, vw * 0.52, vh)
                    tbl_box = (vx + vw * 0.56, vy, vw * 0.44, vh)
                elif fig_box is not None and tbl_box is None:
                    vx, vy, vw, vh = fig_box
                    fig_box = (vx, vy, vw, vh * 0.54)
                    tbl_box = (vx, vy + vh * 0.58, vw, vh * 0.42)
                elif tbl_box is not None and fig_box is None:
                    vx, vy, vw, vh = tbl_box
                    fig_box = (vx, vy, vw, vh * 0.54)
                    tbl_box = (vx, vy + vh * 0.58, vw, vh * 0.42)
            elif fig_spec is not None and fig_box is None:
                fig_box = default_full_vis
            elif tbl_spec is not None and tbl_box is None:
                tbl_box = default_full_vis

        elif bullets_raw and not has_visual:
            if body_ph is None:
                body_ph = slide.shapes.add_textbox(
                    pt_to_emu(margin_x_pt),
                    pt_to_emu(content_top_pt),
                    pt_to_emu(usable_w_pt),
                    pt_to_emu(content_h_pt),
                )
            else:
                cur_l, cur_t, cur_w, cur_h = _box_from_shape(body_ph)
                new_w, new_h = cur_w, cur_h
                max_right_w = max(cur_w, (w_pt * 0.95) - cur_l)
                if cur_w < usable_w_pt * 0.60 and cur_l <= w_pt * 0.25:
                    new_w = min(usable_w_pt, max_right_w)
                elif cur_l + cur_w > w_pt * 0.96:
                    new_w = max(80.0, (w_pt * 0.95) - cur_l)
                if cur_t + cur_h > content_bottom_pt:
                    new_h = max(60.0, content_bottom_pt - cur_t)
                if abs(new_w - cur_w) > 0.1 or abs(new_h - cur_h) > 0.1:
                    _set_shape_box_pt(body_ph, cur_l, cur_t, new_w, new_h)

        # Populate Bullets with margin- & level-aware positive fit check
        if bullets_raw and body_ph is not None:
            btf = body_ph.text_frame
            btf.word_wrap = True
            parsed_bullets: list[tuple[str, int]] = []
            for b_item in bullets_raw:
                if isinstance(b_item, dict):
                    b_txt = str(b_item.get("text", "")).strip()
                    b_lvl = max(0, min(int(b_item.get("level", 0)), 2))
                else:
                    raw_b = str(b_item)
                    b_lvl = 1 if raw_b.startswith(("  -", "  *", "↳", "\t")) else 0
                    b_txt = re.sub(r"^\s*(?:[-•↳]|\*(?!\*))\s*", "", raw_b).strip()
                if b_txt:
                    parsed_bullets.append((b_txt, b_lvl))

            ml = emu_to_pt(btf.margin_left) if btf.margin_left is not None else 7.2
            mr = emu_to_pt(btf.margin_right) if btf.margin_right is not None else 7.2
            mt = emu_to_pt(btf.margin_top) if btf.margin_top is not None else 3.6
            mb = emu_to_pt(btf.margin_bottom) if btf.margin_bottom is not None else 3.6

            fit_body_pt, fit_ok, excess_h = choose_fitting_font_pt(
                [t for t, _ in parsed_bullets],
                emu_to_pt(body_ph.width),
                emu_to_pt(body_ph.height),
                preferred_pt=18.0 if not has_visual else 16.5,
                floor_pt=MIN_BODY_PT,
                line_spacing=1.30,
                para_gap_pt=6.0,
                horiz_margin_pt=ml + mr + 4.0,
                vert_margin_pt=mt + mb + 4.0,
                levels=[lv for _, lv in parsed_bullets],
            )
            if not fit_ok and parsed_bullets:
                fit_errors.append({
                    "slide": slide_number,
                    "element": "body_text",
                    "shape_id": body_ph.shape_id,
                    "floor_pt": MIN_BODY_PT,
                    "excess_height_pt": excess_h,
                    "detail": f"Slide {slide_number} body bullets overflow slot ({emu_to_pt(body_ph.width):.1f}x{emu_to_pt(body_ph.height):.1f}pt) by {excess_h:.1f}pt at {MIN_BODY_PT}pt readability floor.",
                })

            for b_idx, (b_txt, b_lvl) in enumerate(parsed_bullets):
                p = btf.paragraphs[0] if b_idx == 0 else btf.add_paragraph()
                p.level = b_lvl
                p.space_after = Pt(6 if p.level == 0 else 4)
                p.line_spacing = 1.25
                pt_for_level = max(MIN_SUBBODY_PT, fit_body_pt - (1.5 * p.level))
                display_txt = b_txt if body_ph.is_placeholder else f"•  {b_txt}"
                write_formatted_runs(
                    p,
                    display_txt,
                    font_size_pt=pt_for_level,
                    font_name=font_for_custom,
                    rgb_color=body_rgb,
                )

        # Place Figure and/or Table into their distinct (or cleanly partitioned) boxes
        f_meta = None
        t_meta = None
        if fig_spec is not None and fig_box is not None:
            f_meta = place_aspect_locked_figure(
                slide, fig_spec, *fig_box, base_dir, font_name=font_for_custom, slide_number=slide_number
            )
            fit_errors.extend(f_meta.get("fit_errors", []))
        if tbl_spec is not None and tbl_box is not None:
            t_meta = place_academic_table(
                slide, tbl_spec, *tbl_box, font_name=font_for_custom, slide_number=slide_number
            )
            fit_errors.extend(t_meta.get("fit_errors", []))

        if f_meta is not None and t_meta is not None:
            visual_meta = {"figure": f_meta, "table": t_meta}
            if f_meta.get("missing_figure_error"):
                visual_meta["missing_figure_error"] = f_meta["missing_figure_error"]
        elif f_meta is not None:
            visual_meta = f_meta
        elif t_meta is not None:
            visual_meta = t_meta

    # 4. Footer & Slide Number (respecting inherited layout/master `<p:hf>` and `SLIDE_NUMBER` fields)
    if role != "title":
        populated_footer_ph = False
        populated_num_ph = False
        for ph in slide.placeholders:
            ptype = str(ph.placeholder_format.type)
            if "FOOTER" in ptype:
                if footer_text:
                    write_formatted_runs(ph.text_frame.paragraphs[0], footer_text, font_size_pt=10.5, font_name=font_for_custom)
                    populated_footer_ph = True
                elif ph.text_frame.text.strip():
                    populated_footer_ph = True
            elif "SLIDE_NUMBER" in ptype:
                if not ph.text_frame.text.strip() and 'type="slidenum"' not in ph._element.xml:
                    write_formatted_runs(ph.text_frame.paragraphs[0], f"{slide_number} / {total_slides}", font_size_pt=10.5, font_name=font_for_custom)
                populated_num_ph = True

        need_custom_footer = bool(footer_text) and not populated_footer_ph and not footer_state["has_inherited_footer"]
        need_custom_num = not populated_num_ph and not footer_state["has_inherited_slidenum"]

        if need_custom_footer or need_custom_num:
            if need_custom_footer and need_custom_num:
                f_str = f"{footer_text}    |    {slide_number} / {total_slides}"
            elif need_custom_footer:
                f_str = footer_text
            else:
                f_str = f"{slide_number} / {total_slides}"
            fbox = slide.shapes.add_textbox(
                pt_to_emu(w_pt * 0.05),
                pt_to_emu(h_pt * 0.935),
                pt_to_emu(w_pt * 0.90),
                pt_to_emu(h_pt * 0.045),
            )
            fbox.name = "AcademicFooterCounter"
            fp = fbox.text_frame.paragraphs[0]
            fp.alignment = PP_ALIGN.RIGHT
            write_formatted_runs(
                fp,
                f_str,
                font_size_pt=10.5,
                font_name=font_for_custom,
                rgb_color=None if using_custom_template else RGBColor(0x64, 0x74, 0x8B),
            )

    # 5. Speaker Notes
    notes_raw = str(s_spec.get("speaker_notes", "")).strip()
    sec_budget = s_spec.get("speaking_seconds")
    if notes_raw:
        header_tag = f"[Slide {slide_number}/{total_slides} | Role: {role}" + (f" | ~{sec_budget}s]" if sec_budget else "]")
        write_speaker_notes_safe(slide, f"{header_tag}\n{notes_raw}")

    return {
        "slide_number": slide_number,
        "slide_id": int(slide.slide_id),
        "layout_used": slide.slide_layout.name,
        "role": role,
        "fit_errors": fit_errors,
        "overflow_warning": fit_errors[0]["detail"] if fit_errors else None,
        "visual": visual_meta,
    }


def build_deck(
    spec_path: Path,
    output_pptx: Path,
    template_pptx: Path | None = None,
    evidence_map_out: Path | None = None,
    base_dir_override: Path | None = None,
    known_source_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Build a complete academic `.pptx` deck from `deck_spec.json` and optional `template.pptx`."""
    deck_spec = json.loads(spec_path.read_text(encoding="utf-8"))
    base_dir = (base_dir_override or spec_path.parent).resolve()
    meta = deck_spec.get("meta", {})
    lang = str(meta.get("language", "zh"))
    footer_text = str(meta.get("footer_text", "")).strip()
    default_font = "Microsoft YaHei" if lang.startswith("zh") else "Calibri"

    # Explicit `meta.template_pptx` takes priority when author overrode template; otherwise use case `template_pptx`
    tpl_candidate: Path | None = None
    if meta.get("template_pptx"):
        p = Path(str(meta["template_pptx"]))
        tpl_candidate = p if p.is_absolute() else (base_dir / p).resolve()
    elif template_pptx is not None:
        tpl_candidate = template_pptx

    explicit_tpl_requested = (template_pptx is not None) or bool(meta.get("template_pptx"))
    if explicit_tpl_requested and (tpl_candidate is None or not tpl_candidate.is_file()):
        raise FileNotFoundError(f"Explicitly requested template_pptx not found: {tpl_candidate}")

    using_custom_template = False
    removed_demo_slides = 0
    if tpl_candidate and tpl_candidate.is_file():
        prs = Presentation(str(tpl_candidate))
        removed_demo_slides = clear_all_slides_preserve_masters(prs)
        using_custom_template = True
    else:
        prs = create_default_academic_template(language=lang)

    slides_spec = deck_spec.get("slides", [])
    total_slides = len(slides_spec)
    slide_reports: list[dict[str, Any]] = []
    missing_figures: list[str] = []
    all_fit_errors: list[dict[str, Any]] = []

    for idx, s_spec in enumerate(slides_spec, start=1):
        role = str(s_spec.get("narrative_role", "title" if idx == 1 else "content"))
        has_vis = bool(isinstance(s_spec.get("figure"), dict) or isinstance(s_spec.get("table"), dict))
        layout = select_slide_layout(
            prs,
            s_spec.get("layout"),
            role,
            has_vis,
            master_index=s_spec.get("master_index"),
            layout_index=s_spec.get("layout_index"),
            strict_layout=bool(s_spec.get("strict_layout", False)),
        )
        slide = add_slide_collision_safe(prs, layout)
        rep = populate_slide_from_spec(
            prs=prs,
            slide=slide,
            s_spec=s_spec,
            slide_number=idx,
            total_slides=total_slides,
            footer_text=footer_text,
            base_dir=base_dir,
            using_custom_template=using_custom_template,
            default_font_name=default_font,
        )
        if isinstance(rep.get("visual"), dict) and rep["visual"].get("missing_figure_error"):
            missing_figures.append(str(rep["visual"]["missing_figure_error"]))
        all_fit_errors.extend(rep.get("fit_errors", []))
        slide_reports.append(rep)

    output_pptx.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(output_pptx))
    verify_pptx_zip_integrity(output_pptx)
    pptx_hash = hashlib.sha256(output_pptx.read_bytes()).hexdigest()

    ev_path = evidence_map_out or (output_pptx.parent / "slide_evidence_map.json")
    ev_report = export_evidence_map(
        deck_spec,
        ev_path,
        slide_ids=[int(r["slide_id"]) for r in slide_reports],
        pptx_sha256=pptx_hash,
        known_source_ids=known_source_ids,
    )

    return {
        "status": "partial" if (missing_figures or all_fit_errors) else "built",
        "output_pptx": str(output_pptx.resolve()),
        "pptx_sha256": pptx_hash,
        "using_custom_template": using_custom_template,
        "template_used": str(tpl_candidate.resolve()) if (tpl_candidate and tpl_candidate.is_file()) else "builtin_academic_16x9",
        "removed_template_demo_slides": removed_demo_slides,
        "slide_count": len(prs.slides),
        "evidence_map_path": str(ev_path.resolve()),
        "evidence_coverage_ratio": ev_report["coverage_ratio"],
        "missing_figures": missing_figures,
        "fit_errors": all_fit_errors,
        "slides": slide_reports,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Build academic PPTX deck from declarative deck_spec.json")
    ap.add_argument("--spec", type=Path, required=True, help="Path to deck_spec.json")
    ap.add_argument("--output", type=Path, required=True, help="Target output .pptx file")
    ap.add_argument("--template", type=Path, default=None, help="Optional master/layout template .pptx")
    ap.add_argument("--evidence-out", type=Path, default=None, help="Optional output path for slide_evidence_map.json")
    args = ap.parse_args()

    res = build_deck(args.spec, args.output, args.template, args.evidence_out)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["status"] == "built" else 1


if __name__ == "__main__":
    raise SystemExit(main())
