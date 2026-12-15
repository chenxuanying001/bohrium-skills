#!/usr/bin/env python3
"""Independent Native PDF/PNG Preview Renderer & Occurrence-Level Deck Auditor (v3.0).

Key v3.0 capabilities (100% Python 3.10+ compatible):
1. Interface-aware, runtime-bounded preview rendering (`render_pptx_previews`):
   - Resolves `office-renderer` and `pdf-render-tool` by declared adapter interface (supporting
     wrappers), records tool version + `argv`, bounds timeouts, and verifies native LibreOffice
     PDF page count AND aspect-ratio dimensions BEFORE atomic publication.
   - Keeps diagnostic `geometry_preview_<stem>.pdf` strictly isolated from native `<stem>.pdf`,
     wraps diagnostic rendering in exception guards, renders signed chart bars relative to zero,
     and tests interior slide content variance (beyond borders/banners).
   - Generates a **numbered** contact sheet (`Slide 01` ... `Slide NN` with per-row heights and
     preserved page ordinals) plus local cropped PNGs (`previews/flagged_crops/`) for any flagged
     slide regions.
2. Independent Native PDF Visual & Span Audit (`native_pdf_visual_audit`):
   - Distinguishes `pass`, `fail`, `unavailable`, and `not_run`.
   - Inspects rendered PDF text spans, bounding boxes, and font families to detect banner-only
     blank content pages, clipped/missing headlines, and tofu/missing-glyph characters while
     separating benign font substitutions from glyph failures.
3. Preservation-Aware & Occurrence-Level Scientific/Technical Audit (`audit_deck_and_evidence`):
   - Consumes `requested_operation`, `executed_operation`, and `preservation_mode` directly from
     `slide_evidence_map.json`.
   - Validates quantitative claims (including cached native `Chart` series data!) against
     `paper_evidence.json` occurrence records `(value_float, sign, exponent, unit, metric_name,
     condition_or_method, evidence_scope, doc_id)`, rejecting sign/exponent flips, wrong-document
     cites, unknown source paths, and same-number/wrong-condition coincidences.
   - Exposes `issues` at BOTH report top-level and `audit.issues`, plus a `slide_repair_index`.
"""
from __future__ import annotations

import argparse
import io
import json
import math
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageStat
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.oxml.ns import qn

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz  # type: ignore

from contract_guard import _is_real_int, _is_real_num, discover_office_renderer, discover_runtime_tools, load_resources_manifest
from paper_extractor import KNOWN_UNITS_ALT, NUMBER_OCCURRENCE_RE, _parse_numeric_value_and_exp
from template_and_deck_builder import (
    EMU_PER_PT,
    GENERIC_TITLES,
    META_PH_TYPES,
    SAMPLE_TEXT_MARKERS,
    TITLE_PH_TYPES,
    compute_text_jaccard,
    estimate_required_height_emu,
    extract_theme_profile,
    extract_theme_profile_for_master,
    find_repeated_bullet_lines,
    resolve_shape_bbox,
    verify_saved_pptx_integrity,
)

CAPTION_BADGE_PREFIXES = (
    "[方法/机理示意图]",
    "[论文实测数据]",
    "[文献基线对照]",
    "[核心公式推导]",
    "[基线与本文对比]",
    "[实验配置/分类表]",
    "[原文图表引用]",
    "[Method Schematic]",
    "[Empirical Data]",
    "[Cited Prior Work]",
    "[Core Formulation]",
    "[Comparative Data]",
    "[Setup / Taxonomy]",
    "[Source Visual]",
)

OWN_CLAIM_CUES = (
    "our ", "ours", "dcsa", "proposed", "achieves", "reaches", "delivers", "reduces to",
    "本文", "本方法", "我们", "达到", "实现", "降至",
)
BASELINE_CONTRAST_CUES = (
    "from ", "vs", "versus", "compared", "than ", "baseline", "prior", "pruning", "full attention", "et al", "[",
    "由 ", "从 ", "相比", "优于", "高于", "低于", "基线", "对照", "传统", "文献",
)


def _discover_system_fonts() -> list[str]:
    fonts: set[str] = set()
    fc = shutil.which("fc-list")
    if fc:
        try:
            proc = subprocess.run([fc, ":", "family"], capture_output=True, text=True, timeout=8, check=False)
            for ln in proc.stdout.splitlines():
                for part in ln.split(","):
                    p = part.strip()
                    if p:
                        fonts.add(p)
        except Exception:
            pass
    win_fonts = Path(r"C:\Windows\Fonts")
    if win_fonts.is_dir():
        for fp in list(win_fonts.glob("*.tt*"))[:250]:
            fonts.add(fp.stem.lower())
    return sorted(fonts)[:120]


def _probe_tool_version(argv: list[str]) -> str:
    if not argv:
        return ""
    try:
        proc = subprocess.run([*argv, "--version"], capture_output=True, text=True, timeout=4, check=False)
        out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        first = out.splitlines()[0].strip() if out else ""
        return first[:120]
    except Exception:
        return ""


def _make_contact_sheet(
    numbered_pngs: list[tuple[int, Path | None]],
    out_grid_path: Path,
    cols: int = 3,
    flagged_slides: set[int] | None = None,
) -> str | None:
    """Create a numbered contact sheet preserving original 1-based slide numbers and per-row heights."""
    if not numbered_pngs:
        return None
    flagged_slides = flagged_slides or set()
    thumb_w = 420
    label_bar_h = 24
    prepared: list[tuple[int, Image.Image]] = []

    for slide_no, p in numbered_pngs:
        im_thumb: Image.Image | None = None
        if p is not None and p.is_file():
            try:
                with Image.open(p) as im:
                    rgb = im.convert("RGB")
                    tw, th = rgb.size
                    th_scaled = max(160, int(round(thumb_w * (th / max(1, tw)))))
                    im_thumb = rgb.resize((thumb_w, th_scaled), Image.Resampling.LANCZOS)
            except Exception:
                im_thumb = None
        if im_thumb is None:
            # Render an explicit placeholder card so later slide numbers never shift!
            im_thumb = Image.new("RGB", (thumb_w, 236), (254, 242, 242))
            dr_err = ImageDraw.Draw(im_thumb)
            dr_err.text((16, 104), f"Slide {slide_no:02d}: preview raster missing", fill=(153, 27, 27))

        card_h = im_thumb.height + label_bar_h
        is_flagged = slide_no in flagged_slides
        border_col = (220, 38, 38) if is_flagged else (30, 58, 95)
        bar_bg = (185, 28, 28) if is_flagged else (23, 43, 77)
        card = Image.new("RGB", (thumb_w, card_h), (255, 255, 255))
        card.paste(im_thumb, (0, label_bar_h))
        draw = ImageDraw.Draw(card)
        draw.rectangle([0, 0, thumb_w - 1, label_bar_h - 1], fill=bar_bg)
        badge_txt = f"Slide {slide_no:02d}" + ("  [REVIEW]" if is_flagged else "")
        draw.text((10, 5), badge_txt, fill=(255, 255, 255))
        draw.rectangle([0, 0, thumb_w - 1, card_h - 1], outline=border_col, width=(2 if is_flagged else 1))
        prepared.append((slide_no, card))

    n = len(prepared)
    cols_eff = min(max(1, cols), n)
    rows_eff = int(math.ceil(n / cols_eff))
    pad = 16

    row_heights: list[int] = []
    for r in range(rows_eff):
        row_cards = prepared[r * cols_eff : (r + 1) * cols_eff]
        row_heights.append(max((c_im.height for _, c_im in row_cards), default=260))

    grid_w = cols_eff * thumb_w + (cols_eff + 1) * pad
    grid_h = sum(row_heights) + (rows_eff + 1) * pad
    canvas = Image.new("RGB", (grid_w, grid_h), (241, 245, 249))

    cur_y = pad
    for r in range(rows_eff):
        row_cards = prepared[r * cols_eff : (r + 1) * cols_eff]
        for c_idx, (_, card_im) in enumerate(row_cards):
            x = pad + c_idx * (thumb_w + pad)
            canvas.paste(card_im, (x, cur_y))
        cur_y += row_heights[r] + pad

    out_grid_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(str(out_grid_path), format="PNG")
    return str(out_grid_path)


def _export_flagged_region_crops(
    png_by_slide: dict[int, Path],
    flagged_regions: list[dict[str, Any]],
    sw_emu: int,
    sh_emu: int,
    crops_dir: Path,
) -> list[dict[str, Any]]:
    """Export padded PNG crops for flagged slide regions so visual debugging is local and fast."""
    saved_crops: list[dict[str, Any]] = []
    if not flagged_regions:
        return saved_crops
    crops_dir.mkdir(parents=True, exist_ok=True)
    for old_c in crops_dir.glob("slide_*.png"):
        old_c.unlink(missing_ok=True)

    for idx_f, item in enumerate(flagged_regions[:24], 1):
        s_no = int(item.get("slide_number") or 0)
        p = png_by_slide.get(s_no)
        if p is None or not p.is_file():
            continue
        bx = item.get("bbox_emu")
        chk = re.sub(r"[^A-Za-z0-9_]+", "_", str(item.get("check") or "issue")).strip("_")[:28]
        try:
            with Image.open(p) as im:
                iw, ih = im.size
                if isinstance(bx, (list, tuple)) and len(bx) == 4 and sw_emu > 0 and sh_emu > 0:
                    x0 = int(max(0, math.floor((float(bx[0]) / sw_emu) * iw) - 18))
                    y0 = int(max(0, math.floor((float(bx[1]) / sh_emu) * ih) - 18))
                    x1 = int(min(iw, math.ceil(((float(bx[0]) + float(bx[2])) / sw_emu) * iw) + 18))
                    y1 = int(min(ih, math.ceil(((float(bx[1]) + float(bx[3])) / sh_emu) * ih) + 18))
                    if x1 - x0 < 40 or y1 - y0 < 30:
                        x0, y0, x1, y1 = 0, 0, iw, ih
                else:
                    x0, y0, x1, y1 = 0, 0, iw, ih
                cropped = im.crop((x0, y0, x1, y1))
                out_p = crops_dir / f"slide_{s_no:02d}_{chk}_{idx_f:02d}.png"
                cropped.save(str(out_p), format="PNG")
                saved_crops.append({
                    "slide_number": s_no,
                    "check": item.get("check"),
                    "crop_path": str(out_p),
                    "detail": item.get("detail", ""),
                })
        except Exception:
            continue
    return saved_crops


def _extract_chart_summary(chart: Any) -> dict[str, Any]:
    title_txt = ""
    chart_type_str = ""
    try:
        chart_type_str = str(chart.chart_type)
    except Exception:
        chart_type_str = ""
    try:
        if chart.has_title and chart.chart_title and chart.chart_title.has_text_frame:
            title_txt = chart.chart_title.text_frame.text.strip()
    except Exception:
        title_txt = ""
    categories: list[str] = []
    series_list: list[dict[str, Any]] = []
    try:
        for plot in chart.plots:
            try:
                cats = [str(c) for c in (plot.categories or []) if str(c).strip()]
                if cats and not categories:
                    categories = cats
            except Exception:
                pass
            for ser in plot.series:
                sname = ""
                try:
                    sname = str(ser.name or "").strip()
                except Exception:
                    sname = ""
                vals: list[float] = []
                try:
                    vals = [float(v) for v in (ser.values or []) if v is not None and math.isfinite(float(v))]
                except Exception:
                    vals = []
                series_list.append({"name": sname, "values": vals})
    except Exception:
        pass
    return {"title": title_txt, "chart_type": chart_type_str, "categories": categories, "series": series_list}


def _group_child_transform_emu(grp_shp: Any, parent_bbox: tuple[int, int, int, int]) -> tuple[float, float, float, float, float, float]:
    gx, gy, gw, gh = [float(v) for v in parent_bbox]
    ch_x, ch_y, ch_w, ch_h = gx, gy, max(1.0, gw), max(1.0, gh)
    try:
        grp_sp_pr = grp_shp._element.find(qn("p:grpSpPr"))
        xfrm = grp_sp_pr.find(qn("a:xfrm")) if grp_sp_pr is not None else None
        if xfrm is not None:
            ch_off = xfrm.find(qn("a:chOff"))
            ch_ext = xfrm.find(qn("a:chExt"))
            if ch_off is not None and ch_ext is not None:
                ch_x = float(int(ch_off.get("x", "0")))
                ch_y = float(int(ch_off.get("y", "0")))
                ch_w = max(1.0, float(int(ch_ext.get("cx", str(int(gw))))))
                ch_h = max(1.0, float(int(ch_ext.get("cy", str(int(gh))))))
    except Exception:
        pass
    return gx, gy, ch_x, ch_y, gw / ch_w, gh / ch_h


def _draw_shape_on_pdf_page(
    page: Any,
    shp: Any,
    bbox_emu: tuple[int, int, int, int],
    slide: Any,
    s_idx: int,
    sw_pt: float,
    sh_pt: float,
    in_group: bool = False,
) -> None:
    rx, ry, rw, rh_emu = bbox_emu
    x0 = float(rx) / EMU_PER_PT
    y0 = float(ry) / EMU_PER_PT
    w = float(rw) / EMU_PER_PT
    h = float(rh_emu) / EMU_PER_PT
    if w <= 2 or h <= 2:
        return
    rect = fitz.Rect(max(0.0, x0), max(0.0, y0), min(sw_pt, x0 + w), min(sh_pt, y0 + h))
    if rect.is_empty or rect.width <= 3.0 or rect.height <= 3.0:
        return

    if shp.shape_type == MSO_SHAPE_TYPE.GROUP and hasattr(shp, "shapes"):
        gx, gy, ch_x, ch_y, sx, sy = _group_child_transform_emu(shp, bbox_emu)
        page.draw_rect(rect, color=(0.78, 0.84, 0.90), fill=(0.98, 0.99, 1.0), width=0.6)
        for child in shp.shapes:
            cx_emu = int(round(gx + (float(getattr(child, "left", 0) or 0) - ch_x) * sx))
            cy_emu = int(round(gy + (float(getattr(child, "top", 0) or 0) - ch_y) * sy))
            cw_emu = int(round(float(getattr(child, "width", 0) or 0) * sx))
            ch_emu = int(round(float(getattr(child, "height", 0) or 0) * sy))
            _draw_shape_on_pdf_page(page, child, (cx_emu, cy_emu, cw_emu, ch_emu), slide, s_idx, sw_pt, sh_pt, in_group=True)
        return

    if shp.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(shp, "image"):
        try:
            page.insert_image(rect, stream=shp.image.blob, keep_proportion=True)
            page.draw_rect(rect, color=(0.82, 0.86, 0.90), width=0.6)
        except Exception:
            pass
        return

    if getattr(shp, "has_chart", False):
        page.draw_rect(rect, color=(0.72, 0.78, 0.86), fill=(0.98, 0.99, 1.0), width=0.8)
        csum = _extract_chart_summary(shp.chart)
        ctitle = (csum["title"] or "Native Chart") + " [Diagnostic Preview]"
        t_fn = "china-ss" if re.search(r"[\u4e00-\u9fff]", ctitle) else "helv"
        t_rect = fitz.Rect(rect.x0 + 6, rect.y0 + 4, rect.x1 - 6, min(rect.y1 - 4, rect.y0 + 24))
        page.insert_textbox(t_rect, ctitle, fontname=t_fn, fontsize=9.5, color=(0.11, 0.21, 0.36))
        all_vals = [v for s in csum["series"] for v in s["values"]]
        if all_vals and rect.height > 48 and rect.width > 60:
            vmax = max(0.0, max(all_vals))
            vmin = min(0.0, min(all_vals))
            span = max(1e-6, vmax - vmin)
            plot_r = fitz.Rect(rect.x0 + 14, rect.y0 + 26, rect.x1 - 10, rect.y1 - 18)
            # Zero baseline preserving exact positive vs negative bar/point direction!
            zero_y = plot_r.y1 - ((0.0 - vmin) / span) * (plot_r.height - 6.0)
            page.draw_line(fitz.Point(plot_r.x0, zero_y), fitz.Point(plot_r.x1, zero_y), color=(0.48, 0.55, 0.64), width=0.8)
            n_cats = max(len(csum["categories"]), max((len(s["values"]) for s in csum["series"]), default=1))
            n_ser = max(1, len(csum["series"]))
            is_line = "LINE" in csum["chart_type"].upper() or "SCATTER" in csum["chart_type"].upper()
            palette = [(0.13, 0.36, 0.66), (0.16, 0.62, 0.56), (0.85, 0.46, 0.16), (0.48, 0.32, 0.68)]
            band_w = plot_r.width / max(1, n_cats)
            bar_w = max(3.0, (band_w * 0.72) / n_ser)
            for s_i, ser in enumerate(csum["series"][:4]):
                col = palette[s_i % len(palette)]
                prev_pt = None
                for c_i, val in enumerate(ser["values"][:n_cats]):
                    val_y = plot_r.y1 - ((val - vmin) / span) * (plot_r.height - 6.0)
                    if is_line:
                        cx_pt = plot_r.x0 + (c_i + 0.5) * band_w
                        cur_pt = fitz.Point(cx_pt, val_y)
                        page.draw_circle(cur_pt, 2.2, color=col, fill=col)
                        if prev_pt is not None:
                            page.draw_line(prev_pt, cur_pt, color=col, width=1.4)
                        prev_pt = cur_pt
                    else:
                        bx0 = plot_r.x0 + c_i * band_w + band_w * 0.14 + s_i * bar_w
                        y_top = min(zero_y, val_y)
                        y_bot = max(zero_y, val_y)
                        if y_bot - y_top < 1.5:
                            y_bot = y_top + 1.5
                        brect = fitz.Rect(bx0, y_top, min(plot_r.x1, bx0 + bar_w - 1.0), y_bot)
                        page.draw_rect(brect, color=col, fill=col, width=0.3)
            if csum["categories"]:
                for c_i, cat in enumerate(csum["categories"][:n_cats]):
                    cx0 = plot_r.x0 + c_i * band_w
                    crect = fitz.Rect(cx0, plot_r.y1 + 1, cx0 + band_w, rect.y1 - 1)
                    if crect.is_empty or crect.width <= 4.0 or crect.height <= 4.0:
                        continue
                    cfn = "china-ss" if re.search(r"[\u4e00-\u9fff]", cat) else "helv"
                    page.insert_textbox(crect, cat[:12], fontname=cfn, fontsize=7.0, color=(0.30, 0.35, 0.42))
        return

    if getattr(shp, "has_table", False):
        tbl = shp.table
        col_ws_emu = [int(getattr(col, "width", 0) or 0) for col in tbl.columns]
        row_hs_emu = [int(getattr(r, "height", 0) or 0) for r in tbl.rows]
        tot_cw = max(1, sum(col_ws_emu))
        tot_rh = max(1, sum(row_hs_emu))
        col_xs = [x0]
        for cw_e in col_ws_emu:
            col_xs.append(col_xs[-1] + (cw_e / tot_cw) * w)
        row_ys = [y0]
        for rh_e in row_hs_emu:
            row_ys.append(row_ys[-1] + (rh_e / tot_rh) * h)

        for r_i, row in enumerate(tbl.rows):
            for c_i, cell in enumerate(row.cells):
                if getattr(cell, "is_spanned", False):
                    continue
                sw_span = int(getattr(cell, "span_width", 1) or 1) if getattr(cell, "is_merge_origin", False) else 1
                sh_span = int(getattr(cell, "span_height", 1) or 1) if getattr(cell, "is_merge_origin", False) else 1
                cx_end = col_xs[min(len(col_xs) - 1, c_i + sw_span)]
                ry_end = row_ys[min(len(row_ys) - 1, r_i + sh_span)]
                crect = fitz.Rect(col_xs[c_i], row_ys[r_i], min(sw_pt, cx_end), min(sh_pt, ry_end))
                fill_c = (0.11, 0.21, 0.36) if r_i == 0 else ((0.96, 0.97, 0.99) if r_i % 2 == 1 else (1.0, 1.0, 1.0))
                txt_c = (1.0, 1.0, 1.0) if r_i == 0 else (0.12, 0.16, 0.22)
                page.draw_rect(crect, color=(0.78, 0.82, 0.88), fill=fill_c, width=0.5)
                ctxt = cell.text.strip()
                if ctxt:
                    in_rect = fitz.Rect(crect.x0 + 2.5, crect.y0 + 1.5, crect.x1 - 2.5, crect.y1 - 1.5)
                    if in_rect.is_empty or in_rect.width <= 4.0 or in_rect.height <= 4.0:
                        continue
                    c_fn = "china-ss" if re.search(r"[\u4e00-\u9fff]", ctxt) else "helv"
                    cfs = 10.0
                    while cfs >= 6.0:
                        if page.insert_textbox(in_rect, ctxt, fontname=c_fn, fontsize=cfs, color=txt_c) >= 0:
                            break
                        cfs -= 0.75
        return

    if getattr(shp, "has_text_frame", False):
        if in_group:
            page.draw_rect(rect, color=(0.68, 0.76, 0.86), fill=(0.95, 0.97, 1.0), width=0.6)
        tf = shp.text_frame
        is_ph = getattr(shp, "is_placeholder", False)
        is_title = (not in_group) and (
            (slide.shapes.title is not None and shp == slide.shapes.title)
            or (is_ph and shp.placeholder_format.type in TITLE_PH_TYPES)
        )
        is_meta = (not in_group) and is_ph and shp.placeholder_format.type in META_PH_TYPES
        raw_all = tf.text.strip()
        has_cjk = bool(re.search(r"[\u4e00-\u9fff]", raw_all))
        is_cap_box = raw_all.startswith("[")
        lines_out: list[str] = []
        max_pt = 22.0 if is_title else (9.5 if is_meta else (11.5 if in_group else 15.0))
        for p in tf.paragraphs:
            ptxt = p.text.strip()
            if not ptxt:
                continue
            for r in p.runs:
                if r.font.size is not None:
                    max_pt = float(r.font.size.pt)
                    break
            if is_title or is_meta or is_cap_box or in_group or s_idx == 1:
                prefix = ""
            elif has_cjk:
                prefix = "  ▪ " if p.level > 0 else "• "
            else:
                prefix = "  - " if p.level > 0 else "- "
            lines_out.append(prefix + ptxt)
        if lines_out:
            joined = "\n".join(lines_out)
            col = (0.11, 0.21, 0.36) if is_title else ((0.42, 0.47, 0.54) if (is_meta or is_cap_box) else (0.14, 0.18, 0.24))
            fn = "china-ss" if has_cjk else "helv"
            in_box = fitz.Rect(rect.x0 + 2, rect.y0 + 1, rect.x1 - 2, rect.y1 - 1) if in_group else rect
            if in_box.is_empty or in_box.width <= 4.0 or in_box.height <= 4.0:
                return
            fs = min(max_pt, 26.0 if is_title else 16.5)
            while fs >= 6.5:
                rc = page.insert_textbox(in_box, joined, fontname=fn, fontsize=fs, color=col)
                if rc >= 0:
                    break
                fs -= 1.0
            if is_title and s_idx > 1:
                y_line = min(sh_pt - 10, rect.y1 + 2)
                page.draw_line(fitz.Point(rect.x0, y_line), fitz.Point(sw_pt - rect.x0, y_line), color=(0.82, 0.86, 0.91), width=0.8)


def _render_geometry_fallback_pdf(pptx_path: Path, pdf_out: Path) -> None:
    """Diagnostic-only pure-Python geometry + image + chart + group + merged-table PDF preview."""
    prs = Presentation(str(pptx_path))
    sw_emu = int(prs.slide_width)
    sh_emu = int(prs.slide_height)
    sw_pt = float(sw_emu) / EMU_PER_PT
    sh_pt = float(sh_emu) / EMU_PER_PT
    doc = fitz.open()

    for s_idx, slide in enumerate(prs.slides, 1):
        page = doc.new_page(width=sw_pt, height=sh_pt)
        page.draw_rect(fitz.Rect(0, 0, sw_pt, sh_pt), color=(0.85, 0.88, 0.92), fill=(1.0, 1.0, 1.0), width=1.0)
        page.draw_rect(fitz.Rect(0, 0, sw_pt, 5.0), color=(0.11, 0.21, 0.36), fill=(0.11, 0.21, 0.36), width=0)

        for shp in slide.shapes:
            bbox_emu = resolve_shape_bbox(shp, slide.slide_layout, sw_emu, sh_emu)
            _draw_shape_on_pdf_page(page, shp, bbox_emu, slide, s_idx, sw_pt, sh_pt, in_group=False)

    pdf_out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(pdf_out))
    doc.close()


def _check_interior_non_blank(png_path: Path) -> bool:
    """Measure interior grayscale variance excluding top banner and outer borders so banner-only slides fail!"""
    try:
        with Image.open(png_path) as im:
            gray = im.convert("L")
            w, h = gray.size
            # Crop out outer 3% border and top 6% branding stripe
            crop_box = (int(w * 0.03), int(h * 0.06), max(int(w * 0.04), int(w * 0.97)), max(int(h * 0.08), int(h * 0.94)))
            interior = gray.crop(crop_box)
            stat = ImageStat.Stat(interior)
            return float(stat.stddev[0]) > 2.6
    except Exception:
        return False


def _rasterize_pdf_to_pngs(
    pdf_path: Path,
    stage_dir: Path,
    dpi: int,
    pdf_tool_info: dict[str, Any] | None = None,
    timeout_s: int = 30,
) -> tuple[list[tuple[int, Path]], int, str, str]:
    """Render each PDF page to `(page_no_1based, Path)` in `stage_dir`, dispatching by declared interface."""
    doc = fitz.open(str(pdf_path))
    expected_pages = len(doc)
    doc.close()
    if expected_pages <= 0:
        return [], 0, "empty_pdf", ""

    tool_argv = list((pdf_tool_info or {}).get("argv") or [])
    tool_avail = bool((pdf_tool_info or {}).get("available")) and bool(tool_argv)
    iface = str((pdf_tool_info or {}).get("interface") or "").lower()
    if not iface and tool_argv:
        bn = Path(tool_argv[0]).name.lower()
        iface = "mutool_draw" if "mutool" in bn else ("pdftoppm" if "pdftoppm" in bn else "unknown")

    if tool_avail and iface in ("pdftoppm", "mutool_draw"):
        ver = _probe_tool_version(tool_argv)
        try:
            if iface == "pdftoppm":
                prefix = stage_dir / "_ppm_page"
                cmd = [*tool_argv, "-png", "-r", str(dpi), str(pdf_path), str(prefix)]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s, check=False)
                raw_pngs = sorted(stage_dir.glob("_ppm_page*.png"))
                if proc.returncode == 0 and len(raw_pngs) == expected_pages:
                    staged: list[tuple[int, Path]] = []
                    for i, rp in enumerate(raw_pngs, 1):
                        dest = stage_dir / f"slide_{i:02d}.png"
                        rp.replace(dest)
                        staged.append((i, dest))
                    return staged, expected_pages, "pdftoppm", ver
            elif iface == "mutool_draw":
                pattern = stage_dir / "_mu_%02d.png"
                cmd = [*tool_argv, "draw", "-r", str(dpi), "-o", str(pattern), str(pdf_path)]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s, check=False)
                raw_pngs = sorted(stage_dir.glob("_mu_*.png"))
                if proc.returncode == 0 and len(raw_pngs) == expected_pages:
                    staged = []
                    for i, rp in enumerate(raw_pngs, 1):
                        dest = stage_dir / f"slide_{i:02d}.png"
                        rp.replace(dest)
                        staged.append((i, dest))
                    return staged, expected_pages, "mutool", ver
        except Exception:
            pass
        for leftover in stage_dir.glob("_*.png"):
            leftover.unlink(missing_ok=True)

    doc = fitz.open(str(pdf_path))
    staged_fitz: list[tuple[int, Path]] = []
    for p_idx in range(len(doc)):
        pix = doc[p_idx].get_pixmap(dpi=dpi, alpha=False)
        out_png = stage_dir / f"slide_{p_idx + 1:02d}.png"
        pix.save(str(out_png))
        staged_fitz.append((p_idx + 1, out_png))
    doc.close()
    return staged_fitz, expected_pages, "pymupdf", getattr(fitz, "__version__", "pymupdf")


def render_pptx_previews(
    pptx_path: Path,
    output_dir: Path,
    dpi: int = 160,
    runtime_tools: dict[str, Any] | None = None,
    timeout_budget_s: int = 75,
) -> dict[str, Any]:
    """Render `.pptx` to `.pdf` and per-slide `.png` previews + numbered contact sheet with atomic publication."""
    previews_dir = output_dir / "previews"
    previews_dir.mkdir(parents=True, exist_ok=True)

    prs_probe = Presentation(str(pptx_path))
    expected_slides = len(prs_probe.slides)
    expected_ar = float(prs_probe.slide_width) / max(1.0, float(prs_probe.slide_height))

    native_target_pdf = output_dir / f"{pptx_path.stem}.pdf"
    fallback_geom_pdf = output_dir / f"geometry_preview_{pptx_path.stem}.pdf"

    if runtime_tools is None:
        res_manifest = load_resources_manifest([pptx_path.parent, output_dir])
        runtime_tools = discover_runtime_tools(res_manifest)
    office_info = runtime_tools.get("office_renderer") or discover_office_renderer()
    pdf_tool_info = runtime_tools.get("pdf_render_tool") or {"available": False, "argv": []}

    renderer_kind = "none"
    native_render_status = "not_run"
    office_failure_reason = ""
    office_stderr = ""
    office_version = ""
    office_cmd_executed: list[str] = []
    native_pdf_ok = False
    active_pdf: Path | None = None

    office_argv = list(office_info.get("argv") or ([office_info["binary"]] if office_info.get("binary") else []))
    office_iface = str(office_info.get("interface") or "libreoffice_cli")
    office_timeout = max(12, min(45, int(timeout_budget_s * 0.6)))
    raster_timeout = max(10, min(30, int(timeout_budget_s * 0.4)))

    if office_info.get("available") and office_argv and office_iface == "libreoffice_cli":
        office_version = _probe_tool_version(office_argv)
        tmp_prof = Path(tempfile.mkdtemp(prefix="lo_profile_"))
        try:
            prof_uri = tmp_prof.resolve().as_uri()
            with tempfile.TemporaryDirectory(prefix="lo_pdf_") as tmp_out:
                extra_flags = [f"-env:UserInstallation={prof_uri}"]
                for fl in ("--headless", "--norestore", "--nolockcheck", "--nodefault", "--nofirststartwizard"):
                    if fl not in office_argv:
                        extra_flags.append(fl)
                office_cmd_executed = [
                    *office_argv,
                    *extra_flags,
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    tmp_out,
                    str(pptx_path),
                ]
                proc = subprocess.run(office_cmd_executed, capture_output=True, text=True, timeout=office_timeout, check=False)
                office_stderr = (proc.stderr or "").strip()[:400]
                cand_pdf = Path(tmp_out) / f"{pptx_path.stem}.pdf"
                if cand_pdf.is_file() and cand_pdf.stat().st_size > 500:
                    t_doc = fitz.open(str(cand_pdf))
                    t_pages = len(t_doc)
                    first_ar = (float(t_doc[0].rect.width) / max(1.0, float(t_doc[0].rect.height))) if t_pages > 0 else 0.0
                    t_doc.close()
                    if t_pages != expected_slides:
                        native_render_status = "fail"
                        office_failure_reason = f"wrong_pdf_page_count_expected_{expected_slides}_got_{t_pages}"
                    elif abs(first_ar - expected_ar) / max(1e-6, expected_ar) > 0.06:
                        native_render_status = "fail"
                        office_failure_reason = f"pdf_aspect_ratio_mismatch_{first_ar:.3f}_vs_{expected_ar:.3f}"
                    else:
                        # Stage copy atomically via temp file
                        tmp_native = output_dir / f".tmp_{pptx_path.stem}.pdf"
                        shutil.copy2(cand_pdf, tmp_native)
                        tmp_native.replace(native_target_pdf)
                        fallback_geom_pdf.unlink(missing_ok=True)
                        native_pdf_ok = True
                        native_render_status = "pass"
                        active_pdf = native_target_pdf
                        renderer_kind = "libreoffice_headless_native"
                else:
                    native_render_status = "fail"
                    office_failure_reason = f"conversion_failed_rc_{proc.returncode}"
        except subprocess.TimeoutExpired:
            native_render_status = "fail"
            office_failure_reason = "conversion_timeout"
            office_stderr = f"LibreOffice headless conversion timed out after {office_timeout}s."
        except Exception as exc:
            native_render_status = "fail"
            office_failure_reason = "conversion_exception"
            office_stderr = f"LibreOffice execution exception: {exc}"
        finally:
            shutil.rmtree(tmp_prof, ignore_errors=True)
    else:
        native_render_status = "unavailable"
        office_failure_reason = "office_binary_absent"

    if not native_pdf_ok:
        native_target_pdf.unlink(missing_ok=True)
        try:
            tmp_geom = output_dir / f".tmp_geom_{pptx_path.stem}.pdf"
            _render_geometry_fallback_pdf(pptx_path, tmp_geom)
            tmp_geom.replace(fallback_geom_pdf)
            active_pdf = fallback_geom_pdf
            renderer_kind = (
                "pymupdf_geometry_preview_fallback_after_office_error"
                if office_info.get("available")
                else "pymupdf_geometry_preview_fallback_no_office_binary"
            )
        except Exception as exc:
            office_stderr = (office_stderr + f" | Diagnostic geometry fallback error: {exc}").strip(" |")
            active_pdf = None
            renderer_kind = "render_failed"

    png_paths: list[Path] = []
    png_by_slide: dict[int, Path] = {}
    non_blank_flags: list[bool] = []
    pdf_page_count = 0
    pdf_rasterizer_used = "none"
    pdf_rasterizer_version = ""
    grid_path: str | None = None

    if active_pdf is not None and active_pdf.is_file():
        try:
            with tempfile.TemporaryDirectory(prefix="ppt_png_stage_") as stage_str:
                stage_dir = Path(stage_str)
                staged_pairs, pdf_page_count, pdf_rasterizer_used, pdf_rasterizer_version = _rasterize_pdf_to_pngs(
                    active_pdf, stage_dir, dpi=dpi, pdf_tool_info=pdf_tool_info, timeout_s=raster_timeout,
                )
                if len(staged_pairs) == expected_slides:
                    staged_map = dict(staged_pairs)
                    numbered_for_grid = [(sno, staged_map.get(sno)) for sno in range(1, expected_slides + 1)]
                    staged_grid = stage_dir / "overview_grid.png"
                    _make_contact_sheet(numbered_for_grid, staged_grid)

                    # Stage all replacements inside a sibling temp directory and swap atomically so old PNGs are never lost mid-copy!
                    publish_tmp = output_dir / ".tmp_previews_swap"
                    if publish_tmp.exists():
                        shutil.rmtree(publish_tmp, ignore_errors=True)
                    publish_tmp.mkdir(parents=True, exist_ok=True)
                    for sno, sp in staged_pairs:
                        shutil.copy2(sp, publish_tmp / sp.name)
                    if staged_grid.is_file():
                        shutil.copy2(staged_grid, publish_tmp / "overview_grid.png")

                    # All new files verified ready -> publish cleanly into previews_dir
                    for old_png in previews_dir.glob("slide_*.png"):
                        old_png.unlink(missing_ok=True)
                    (previews_dir / "overview_grid.png").unlink(missing_ok=True)
                    for sno, sp in staged_pairs:
                        dest = previews_dir / sp.name
                        (publish_tmp / sp.name).replace(dest)
                        png_paths.append(dest)
                        png_by_slide[sno] = dest
                        non_blank_flags.append(_check_interior_non_blank(dest))
                    if (publish_tmp / "overview_grid.png").is_file():
                        dest_grid = previews_dir / "overview_grid.png"
                        (publish_tmp / "overview_grid.png").replace(dest_grid)
                        grid_path = str(dest_grid)
                    shutil.rmtree(publish_tmp, ignore_errors=True)
        except Exception as exc:
            office_stderr = (office_stderr + f" | PDF preview rasterize error: {exc}").strip(" |")

    return {
        "office_renderer_available": bool(office_info.get("available")),
        "office_binary": office_info.get("binary"),
        "office_interface": office_iface,
        "office_version": office_version,
        "office_argv_executed": office_cmd_executed,
        "pdf_rasterizer_used": pdf_rasterizer_used,
        "pdf_rasterizer_version": pdf_rasterizer_version,
        "renderer_kind": renderer_kind,
        "native_render_status": native_render_status,
        "is_native_office_render": native_pdf_ok,
        "office_failure_reason": office_failure_reason if not native_pdf_ok else None,
        "office_stderr_note": office_stderr,
        "pdf_path": str(active_pdf) if (active_pdf and active_pdf.is_file()) else None,
        "native_office_pdf_path": str(native_target_pdf) if native_pdf_ok else None,
        "geometry_preview_pdf_path": str(fallback_geom_pdf) if (not native_pdf_ok and fallback_geom_pdf.is_file()) else None,
        "pdf_page_count": pdf_page_count,
        "png_dir": str(previews_dir),
        "png_paths": [str(p) for p in png_paths],
        "png_by_slide": {str(k): str(v) for k, v in png_by_slide.items()},
        "overview_grid_png": grid_path,
        "all_previews_non_blank": (len(non_blank_flags) == expected_slides) and all(non_blank_flags),
    }


def _audit_native_pdf_document(
    native_pdf_path: Path | None,
    is_native_render: bool,
    office_available: bool,
    expected_slides: int,
    expected_titles: dict[int, str],
    slides_with_visuals: set[int],
    theme_fonts: dict[str, Any],
) -> dict[str, Any]:
    """Independent span, coordinate, glyph, and content audit on a native LibreOffice PDF."""
    if not is_native_render or native_pdf_path is None or not native_pdf_path.is_file():
        status = "fail" if office_available else "unavailable"
        return {
            "status": status,
            "passed": (not office_available),
            "observed_fonts": [],
            "font_substitutions": [],
            "banner_only_pages": [],
            "missing_title_pages": [],
            "tofu_or_glyph_errors": [],
            "out_of_page_spans": [],
        }

    observed_fonts: set[str] = set()
    banner_only_pages: list[int] = []
    missing_title_pages: list[int] = []
    tofu_errors: list[str] = []
    out_of_page: list[str] = []

    doc = fitz.open(str(native_pdf_path))
    pdf_pages = len(doc)
    for p_i in range(pdf_pages):
        sno = p_i + 1
        page = doc[p_i]
        pw, ph = float(page.rect.width), float(page.rect.height)
        pdict = page.get_text("dict")
        page_spans: list[tuple[str, list[float], str]] = []
        for blk in pdict.get("blocks", []):
            if blk.get("type") != 0:
                continue
            for ln in blk.get("lines", []):
                for sp in ln.get("spans", []):
                    st = str(sp.get("text") or "").strip()
                    if not st:
                        continue
                    fn = str(sp.get("font") or "")
                    bb = [float(v) for v in sp.get("bbox", [0, 0, 0, 0])]
                    if fn:
                        observed_fonts.add(fn)
                    page_spans.append((st, bb, fn))
                    if "\ufffd" in st or "□" in st or ".notdef" in fn.lower():
                        tofu_errors.append(f"Page {sno}: missing glyph / tofu in '{st[:36]}' (font={fn})")
                    if bb[0] < -pw * 0.03 or bb[2] > pw * 1.03 or bb[1] < -ph * 0.03 or bb[3] > ph * 1.03:
                        out_of_page.append(f"Page {sno}: span outside canvas bounds '{st[:28]}'")

        full_page_txt = " ".join(s[0] for s in page_spans)
        exp_t = expected_titles.get(sno, "").strip()
        if exp_t:
            probe_prefix = re.sub(r"\s+", "", exp_t[:12]).lower()
            norm_pdf_txt = re.sub(r"\s+", "", full_page_txt).lower()
            if probe_prefix and len(probe_prefix) >= 4 and probe_prefix not in norm_pdf_txt:
                missing_title_pages.append(sno)

        # Detect banner-only blank content slide (no body spans in [14%..88% height] and no embedded images/visuals)
        if sno > 1:
            body_spans = [s for s in page_spans if (ph * 0.14) <= s[1][1] <= (ph * 0.88)]
            has_imgs = len(page.get_images()) > 0 or (sno in slides_with_visuals and len(page.get_drawings()) > 12)
            if not body_spans and not has_imgs:
                banner_only_pages.append(sno)
    doc.close()

    declared_fonts = {
        str(v).lower()
        for k, v in (theme_fonts or {}).items()
        if k in ("major_latin", "major_ea", "minor_latin", "minor_ea") and v
    }
    substitutions: list[str] = []
    if declared_fonts and observed_fonts:
        obs_low = " ".join(f.lower() for f in observed_fonts)
        for df in sorted(declared_fonts):
            base_tok = df.split()[0]
            if base_tok and base_tok not in obs_low:
                substitutions.append(f"Template font '{df}' substituted during headless render")

    ok = (
        pdf_pages == expected_slides
        and not banner_only_pages
        and not missing_title_pages
        and not tofu_errors
        and not out_of_page
    )
    return {
        "status": "pass" if ok else "fail",
        "passed": ok,
        "pdf_page_count": pdf_pages,
        "observed_fonts": sorted(observed_fonts)[:25],
        "font_substitutions": substitutions,
        "banner_only_pages": banner_only_pages,
        "missing_title_pages": missing_title_pages,
        "tofu_or_glyph_errors": tofu_errors,
        "out_of_page_spans": out_of_page,
    }


def _bbox_overlap_ratio(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax0, ay0, aw, ah = a
    bx0, by0, bw, bh = b
    ix = max(0, min(ax0 + aw, bx0 + bw) - max(ax0, bx0))
    iy = max(0, min(ay0 + ah, by0 + bh) - max(ay0, by0))
    inter = ix * iy
    if inter <= 0:
        return 0.0
    min_area = max(1, min(aw * ah, bw * bh))
    return inter / min_area


def _resolve_slide_title_text(slide: Any, allow_top_shape_fallback: bool = False) -> tuple[Any | None, str]:
    t_shp = slide.shapes.title
    if t_shp is not None and getattr(t_shp, "has_text_frame", False):
        txt = t_shp.text_frame.text.strip()
        if txt:
            return t_shp, txt
    for shp in slide.shapes:
        if getattr(shp, "is_placeholder", False) and shp.placeholder_format.type in TITLE_PH_TYPES and shp.has_text_frame:
            txt = shp.text_frame.text.strip()
            if txt:
                return shp, txt
    if allow_top_shape_fallback:
        top_cands: list[tuple[int, Any, str]] = []
        for shp in slide.shapes:
            if getattr(shp, "has_text_frame", False):
                txt = shp.text_frame.text.strip()
                if txt and not (getattr(shp, "is_placeholder", False) and shp.placeholder_format.type in META_PH_TYPES):
                    top_cands.append((int(getattr(shp, "top", 0) or 0), shp, txt))
        if top_cands:
            top_cands.sort(key=lambda x: x[0])
            return top_cands[0][1], top_cands[0][2].splitlines()[0].strip()
    return t_shp, ""


def _collect_recursive_shape_evidence(
    shp: Any,
    bbox_emu: tuple[int, int, int, int],
    sw: int,
    sh: int,
    slide_idx: int,
    slide_text_parts: list[str],
    chart_data_tokens: list[tuple[float, str]],
    ar_violations: list[str],
    flagged_regions: list[dict[str, Any]],
    in_group: bool = False,
) -> None:
    if shp.shape_type == MSO_SHAPE_TYPE.GROUP and hasattr(shp, "shapes"):
        gx, gy, ch_x, ch_y, sx, sy = _group_child_transform_emu(shp, bbox_emu)
        for child in shp.shapes:
            cx = int(round(gx + (float(getattr(child, "left", 0) or 0) - ch_x) * sx))
            cy = int(round(gy + (float(getattr(child, "top", 0) or 0) - ch_y) * sy))
            cw = int(round(float(getattr(child, "width", 0) or 0) * sx))
            ch = int(round(float(getattr(child, "height", 0) or 0) * sy))
            _collect_recursive_shape_evidence(
                child, (cx, cy, cw, ch), sw, sh, slide_idx,
                slide_text_parts, chart_data_tokens, ar_violations, flagged_regions, in_group=True,
            )
        return

    if shp.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(shp, "image"):
        try:
            with Image.open(io.BytesIO(shp.image.blob)) as im:
                iw, ih = im.size
            cl = float(getattr(shp, "crop_left", 0.0) or 0.0)
            cr = float(getattr(shp, "crop_right", 0.0) or 0.0)
            ct = float(getattr(shp, "crop_top", 0.0) or 0.0)
            cb = float(getattr(shp, "crop_bottom", 0.0) or 0.0)
            eff_w_px = iw * max(0.05, 1.0 - cl - cr)
            eff_h_px = ih * max(0.05, 1.0 - ct - cb)
            native_ar = eff_w_px / eff_h_px
            placed_ar = bbox_emu[2] / max(1, bbox_emu[3])
            dist = abs(placed_ar - native_ar) / max(1e-6, native_ar)
            out_bounds = (
                bbox_emu[0] < -int(sw * 0.01)
                or bbox_emu[1] < -int(sh * 0.01)
                or (bbox_emu[0] + bbox_emu[2]) > int(sw * 1.01)
                or (bbox_emu[1] + bbox_emu[3]) > int(sh * 1.01)
            )
            if dist > 0.02 or out_bounds:
                msg = f"Slide {slide_idx} '{shp.name}': distortion={dist:.3f}, out_of_bounds={out_bounds}"
                ar_violations.append(msg)
                flagged_regions.append({
                    "slide_number": slide_idx,
                    "check": "figure_aspect_ratio_and_bounds",
                    "bbox_emu": list(bbox_emu),
                    "detail": msg,
                })
        except Exception as exc:
            ar_violations.append(f"Slide {slide_idx} image decode error: {exc}")

    if getattr(shp, "has_chart", False):
        csum = _extract_chart_summary(shp.chart)
        if csum["title"]:
            slide_text_parts.append(csum["title"])
        for ser in csum["series"]:
            sname = ser["name"]
            if sname:
                slide_text_parts.append(sname)
            for v in ser["values"]:
                chart_data_tokens.append((v, sname or csum["title"] or "chart_series"))

    if getattr(shp, "has_table", False):
        for row in shp.table.rows:
            row_cells = [
                c.text.strip()
                for c in row.cells
                if not getattr(c, "is_spanned", False) and c.text.strip()
            ]
            if row_cells:
                slide_text_parts.append(" ".join(row_cells))

    if in_group and getattr(shp, "has_text_frame", False):
        for p in shp.text_frame.paragraphs:
            ptxt = p.text.strip()
            if ptxt:
                slide_text_parts.append(ptxt)


def _master_declares_ea_font(slide: Any) -> bool:
    """Check if the slide's own layout/master theme declares a non-empty East Asian (`<a:ea>`) typeface."""
    try:
        master = slide.slide_layout.slide_master
        prof = extract_theme_profile_for_master(master)
        return bool(prof.get("minor_ea") or prof.get("major_ea"))
    except Exception:
        return False


def _verify_slide_numbers_against_occurrences(
    all_slide_texts: list[tuple[int, str]],
    chart_values_by_slide: dict[int, list[tuple[float, str]]],
    ev_rows_by_slide: dict[int, dict[str, Any]],
    paper_ev: dict[str, Any],
    doc_by_lookup_key: dict[str, dict[str, Any]],
    n_slides: int,
    constraints: dict[str, Any],
) -> tuple[int, list[str]]:
    """Validate quantitative tokens AND cached chart series values against occurrence-level paper evidence."""
    occurrences = paper_ev.get("verbatim_numbers") or []
    unverified: list[str] = []
    checked_count = 0

    if not occurrences and not paper_ev.get("sections") and not paper_ev.get("tables"):
        return 0, []

    # Allowed metadata numbers (talk duration, total slide count)
    allowed_meta_floats: set[float] = {float(n_slides)}
    dur_val = (constraints.get("frozen") or constraints).get("duration_minutes") or constraints.get("duration_minutes")
    if _is_real_num(dur_val):
        allowed_meta_floats.add(round(float(dur_val), 4))

    def _float_matches(a: float, b: float) -> bool:
        if a == b:
            return True
        # Require exact sign & magnitude agreement within 1e-6 relative tolerance (never matching -12 with +12 or 1e-4 with 1e-2!)
        if (a < 0) != (b < 0):
            return False
        scale = max(1e-12, max(abs(a), abs(b)))
        return (abs(a - b) / scale) <= 1e-5

    def _unit_compatible(slide_unit: str, occ: dict[str, Any]) -> bool:
        if not slide_unit:
            return True
        su = slide_unit.strip()
        cand_units = {
            str(occ.get("unit") or "").strip(),
            str(occ.get("original_unit") or "").strip(),
            str(occ.get("header_unit") or "").strip(),
        } - {""}
        if su in cand_units:
            return True
        # Equivalence pairs (`μs` == `us`, `×` == `fold` == `倍`)
        equiv_groups = [{"μs", "us"}, {"μm", "um"}, {"×", "fold", "倍"}, {"fps", "FPS"}]
        for eg in equiv_groups:
            if su in eg and (cand_units & eg):
                return True
        return False

    for s_no, stxt in all_slide_texts:
        ev_row = ev_rows_by_slide.get(s_no, {})
        # Resolve which document(s) this slide explicitly cites
        cited_doc_ids: set[str] = set()
        cited_visual_ids: set[str] = set()
        for el in (ev_row.get("evidence_links") or []):
            if not isinstance(el, dict):
                continue
            sf = str(el.get("doc_id") or el.get("source_file") or "").strip()
            if sf:
                sf_res = str(Path(sf).resolve()) if Path(sf).exists() else sf
                d_match = doc_by_lookup_key.get(sf_res) or doc_by_lookup_key.get(sf) or doc_by_lookup_key.get(Path(sf).name)
                if d_match and d_match.get("doc_id"):
                    cited_doc_ids.add(str(d_match["doc_id"]))
            ft = str(el.get("figure_or_table_id") or "").strip()
            if ft:
                cited_visual_ids.add(ft.lower())
        if ev_row.get("visual_id") and ev_row.get("visual_id") != "preserved_native_visual":
            cited_visual_ids.add(str(ev_row["visual_id"]).lower())

        doc_scoped_occs = [
            o for o in occurrences
            if (not cited_doc_ids) or (str(o.get("doc_id") or "") in cited_doc_ids)
        ]

        # 1. Check cached native Chart series data values on slides citing paper evidence!
        for c_val, ser_name in chart_values_by_slide.get(s_no, []):
            checked_count += 1
            if any(_float_matches(c_val, mf) for mf in allowed_meta_floats):
                continue
            matched_chart_occ = [
                o for o in doc_scoped_occs
                if o.get("value_float") is not None and _float_matches(c_val, float(o["value_float"]))
            ]
            if not matched_chart_occ:
                unverified.append(f"Slide {s_no} chart '{ser_name}': cached datum {c_val:g} not found in cited source document")

        # 2. Check prose/bullet/table quantitative tokens with sign, exponent, unit, metric & scope context
        cleaned_stxt = re.sub(
            r"(?:Fig(?:ure)?\.?|图|Table|Tab\.?|表|Scheme|Algorithm|算法|Eq\.?|p\.|页|Slide|Excerpt:\s*\d+/)\s*\(?\s*S?\d+[A-Za-z]?\s*\)?",
            " ",
            stxt,
            flags=re.I,
        )
        cleaned_stxt = re.sub(r"\[\d+(?:\s*[-,]\s*\d+)*\]", " ", cleaned_stxt)
        cleaned_stxt = re.sub(r"\b\d+\s*/\s*\d+\b", " ", cleaned_stxt)

        # CRITICAL: Never split on decimal points inside numbers (e.g. `88.7%`, `-3.4e-4`, `38.5 ms`)!
        for sent in re.split(r"(?:[\n。！？!?；;]+|(?<!\d)\.(?!\d)|\.(?=\s+|$))", cleaned_stxt):
            sent_s = sent.strip()
            if not sent_s:
                continue
            sent_low = sent_s.lower()
            for nm in NUMBER_OCCURRENCE_RE.finditer(sent_s):
                sign_s = (nm.group("sign") or "").strip()
                digits_s = (nm.group("digits") or "").strip()
                exp_s = (nm.group("exp") or "").strip()
                unit_s = (nm.group("unit") or "").strip()
                pm_s = (nm.group("pm") or "").strip()

                # Check only quantitative claims (with unit, decimal, scientific exponent, explicit sign, or ±)
                is_quant = bool(unit_s or exp_s or pm_s or sign_s or ("." in digits_s))
                if not is_quant:
                    continue
                # Skip common context-length shorthand like `32k` / `64k` if immediately followed by `k` (already excluded by lookahead) or bare years
                _, val_f, norm_sign, exp_int = _parse_numeric_value_and_exp(sign_s, digits_s, exp_s)
                if val_f is None:
                    continue
                if not unit_s and not sign_s and not exp_s and any(_float_matches(val_f, mf) for mf in allowed_meta_floats):
                    continue

                raw_m = re.sub(r"\s+", " ", nm.group(0)).strip()
                checked_count += 1

                # Match value + sign + exponent in cited document(s)
                val_matches = [
                    o for o in doc_scoped_occs
                    if o.get("value_float") is not None
                    and _float_matches(val_f, float(o["value_float"]))
                    and (exp_int is None or o.get("exponent") == exp_int)
                    and (norm_sign != "-" or o.get("sign") == "-")
                ]
                if not val_matches:
                    other_doc_matches = [
                        o for o in occurrences
                        if o.get("value_float") is not None and _float_matches(val_f, float(o["value_float"]))
                    ]
                    if other_doc_matches and cited_doc_ids:
                        unverified.append(f"Slide {s_no}: '{raw_m}' belongs to uncited document {[o.get('doc_id') for o in other_doc_matches[:2]]}, not cited {sorted(cited_doc_ids)}")
                    else:
                        unverified.append(f"Slide {s_no}: '{raw_m}' not found in paper occurrences (sign/exponent/value check)")
                    continue

                unit_matches = [o for o in val_matches if _unit_compatible(unit_s, o)]
                if not unit_matches:
                    obs_u = sorted({str(o.get("unit") or "") for o in val_matches})
                    unverified.append(f"Slide {s_no}: '{raw_m}' unit/metric mismatch (paper has unit {obs_u} for value {val_f:g})")
                    continue

                # Metric / condition / scope check:
                # A) If every matching occurrence is `prior_work_baseline`, reject claiming it solely as own achievement without baseline/comparison cues!
                scopes = {str(o.get("evidence_scope") or "") for o in unit_matches}
                if scopes == {"prior_work_baseline"}:
                    claims_own = any(c in sent_low for c in OWN_CLAIM_CUES)
                    mentions_baseline_or_contrast = any(bc in sent_low for bc in BASELINE_CONTRAST_CUES)
                    if claims_own and not mentions_baseline_or_contrast:
                        unverified.append(f"Slide {s_no}: prior-work baseline value '{raw_m}' misattributed as this paper's own result")
                        continue

                # B) For unitless numbers occurring ONLY in table cells with explicit column headers,
                # check a tight local window (±20 chars around the token) to catch cross-column metric misattribution!
                if not unit_s and all(o.get("locator_kind") == "table_cell" for o in unit_matches):
                    METRIC_FAMILIES = (
                        ("accuracy", ("accuracy", "acc", "准确率", "精度")),
                        ("latency", ("latency", "delay", "延迟", "耗时")),
                        ("memory", ("memory", "vram", "ram", "显存", "内存")),
                        ("throughput", ("throughput", "fps", "吞吐")),
                    )
                    local_win = sent_s[max(0, nm.start() - 20) : min(len(sent_s), nm.end() + 20)].lower()
                    local_fams = {fam for fam, kws in METRIC_FAMILIES if any(kw in local_win for kw in kws)}
                    if len(local_fams) == 1:
                        only_fam = next(iter(local_fams))
                        occ_fams: set[str] = set()
                        for o in unit_matches:
                            col_lbl = str(o.get("metric_name") or "").lower()
                            for fam, kws in METRIC_FAMILIES:
                                if any(kw in col_lbl for kw in kws):
                                    occ_fams.add(fam)
                        if occ_fams and only_fam not in occ_fams:
                            unverified.append(
                                f"Slide {s_no}: '{raw_m}' claimed under '{only_fam}' but only occurs under {sorted(occ_fams)} in source"
                            )

    return checked_count, unverified


def audit_deck_and_evidence(
    pptx_path: Path,
    evidence_map_path: Path | None = None,
    paper_evidence_path: Path | None = None,
    template_pptx: Path | None = None,
    constraints: dict[str, Any] | None = None,
    render_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run scientific, package, preservation, pacing, and native-render quality checks on `.pptx`."""
    checks: dict[str, dict[str, Any]] = {}
    issues: list[dict[str, Any]] = []
    flagged_regions: list[dict[str, Any]] = []
    constraints = constraints or {}

    # Check 1: Semantic PPTX round-trip openability, unique shape IDs, r:* bindings & internal slide links
    pkg_check = verify_saved_pptx_integrity(pptx_path)
    try:
        prs = Presentation(str(pptx_path))
    except Exception as exc:
        return {
            "passed": False,
            "checks": {"pptx_roundtrip_and_xml_integrity": {"status": "fail", "passed": False, "error": str(exc)}},
            "issues": [{"severity": "P0", "check": "pptx_roundtrip_and_xml_integrity", "detail": str(exc)}],
            "slide_repair_index": {},
        }

    c1_ok = bool(pkg_check["passed"]) and len(prs.slides) > 0
    checks["pptx_roundtrip_and_xml_integrity"] = {
        "status": "pass" if c1_ok else "fail",
        "passed": c1_ok,
        "slide_count": len(prs.slides),
        "package_errors": pkg_check["errors"],
    }
    if not c1_ok:
        issues.append({
            "severity": "P0",
            "check": "pptx_roundtrip_and_xml_integrity",
            "detail": f"Package integrity errors: {pkg_check['errors'][:5]}",
        })

    n_slides = len(prs.slides)
    sw, sh = int(prs.slide_width), int(prs.slide_height)

    ev_map = json.loads(evidence_map_path.read_text(encoding="utf-8")) if (evidence_map_path and evidence_map_path.is_file()) else {}
    paper_ev = json.loads(paper_evidence_path.read_text(encoding="utf-8")) if (paper_evidence_path and paper_evidence_path.is_file()) else {}

    # Read exact v3 preservation contract fields (`requested_operation`, `executed_operation`, `preservation_mode`)!
    kept_slide_numbers: set[int] = set()
    in_place_slide_numbers: set[int] = set()
    ev_rows_by_slide: dict[int, dict[str, Any]] = {}
    for s_row in ev_map.get("slides", []) if isinstance(ev_map, dict) else []:
        sno = int(s_row.get("slide_number") or 0)
        ev_rows_by_slide[sno] = s_row
        req_op = str(s_row.get("requested_operation") or s_row.get("operation") or s_row.get("action") or "").lower()
        exec_op = str(s_row.get("executed_operation") or s_row.get("operation") or s_row.get("action") or "").lower()
        pmode = str(s_row.get("preservation_mode") or "").lower()
        if req_op == "keep" or exec_op in ("keep", "retemplated_keep") or pmode in ("same_package_readonly", "cross_package_migrated_keep"):
            kept_slide_numbers.add(sno)
            in_place_slide_numbers.add(sno)
        elif req_op == "edit_in_place" or "edit_in_place" in exec_op or pmode in ("same_package_targeted_edit", "cross_package_migrated_edit"):
            in_place_slide_numbers.add(sno)

    # Check 2: Frozen slide-count compliance (advisory `suggested_slide_count` is NEVER enforced as a hard failure!)
    frozen_c = constraints.get("frozen") if isinstance(constraints.get("frozen"), dict) else constraints
    exact_tgt = frozen_c.get("exact_slide_count")
    lo = frozen_c.get("min_slides")
    hi = frozen_c.get("max_slides")
    plan_tgt = constraints.get("target_slide_count") if constraints.get("frozen") is None else None
    suggested_tgt = constraints.get("suggested_slide_count")

    if _is_real_int(exact_tgt) and int(exact_tgt) > 0:
        c2_ok = (n_slides == int(exact_tgt))
    elif (_is_real_int(lo) and int(lo) > 0) or (_is_real_int(hi) and int(hi) > 0):
        c2_ok = (n_slides >= int(lo or 1)) and (n_slides <= int(hi or 999))
    elif _is_real_int(plan_tgt) and int(plan_tgt) > 0:
        c2_ok = (n_slides == int(plan_tgt))
    else:
        c2_ok = n_slides >= 1

    checks["exact_slide_count_compliance"] = {
        "status": "pass" if c2_ok else "fail",
        "passed": c2_ok,
        "actual_slides": n_slides,
        "frozen_exact_slide_count": exact_tgt,
        "frozen_min_slides": lo,
        "frozen_max_slides": hi,
        "suggested_slide_count": suggested_tgt,
    }
    if not c2_ok:
        issues.append({
            "severity": "P0",
            "check": "exact_slide_count_compliance",
            "detail": f"Slide count {n_slides} violates frozen exact={exact_tgt}, range=[{lo}, {hi}].",
        })

    # Check 3: Master & layout placeholder inheritance
    tmpl_dims_match = True
    if template_pptx and template_pptx.is_file():
        try:
            t_prs = Presentation(str(template_pptx))
            tmpl_dims_match = (int(t_prs.slide_width) == sw and int(t_prs.slide_height) == sh)
        except Exception:
            tmpl_dims_match = True

    placeholder_slides = 0
    sample_leftovers: list[int] = []
    for idx, slide in enumerate(prs.slides, 1):
        used_ph = any(getattr(shp, "is_placeholder", False) for shp in slide.shapes)
        lay_has_ph = len(slide.slide_layout.placeholders) > 0
        if used_ph or not lay_has_ph or idx in in_place_slide_numbers:
            placeholder_slides += 1
        all_txt = " ".join(shp.text_frame.text for shp in slide.shapes if getattr(shp, "has_text_frame", False)).lower()
        if any(m in all_txt for m in SAMPLE_TEXT_MARKERS):
            sample_leftovers.append(idx)

    c3_ok = tmpl_dims_match and (placeholder_slides == n_slides) and len(sample_leftovers) == 0 and len(prs.slide_masters) >= 1
    checks["master_and_layout_inheritance"] = {
        "status": "pass" if c3_ok else "fail",
        "passed": c3_ok,
        "template_dimensions_preserved": tmpl_dims_match,
        "slides_using_layout_placeholders": f"{placeholder_slides}/{n_slides}",
        "leftover_sample_slides": sample_leftovers,
    }
    if not c3_ok:
        issues.append({
            "severity": "P0",
            "check": "master_and_layout_inheritance",
            "detail": f"dims_match={tmpl_dims_match}, ph_slides={placeholder_slides}/{n_slides}, samples={sample_leftovers}",
        })

    # Check 4..10 per-slide audit loop
    generic_title_slides: list[int] = []
    overflow_violations: list[str] = []
    font_floor_violations: list[str] = []
    overlap_violations: list[str] = []
    ar_violations: list[str] = []
    notes_violations: list[str] = []
    all_slide_texts: list[tuple[int, str]] = []
    chart_values_by_slide: dict[int, list[tuple[float, str]]] = {}
    expected_titles_by_slide: dict[int, str] = {}
    slides_with_visuals: set[int] = set()

    for idx, slide in enumerate(prs.slides, 1):
        is_kept = idx in kept_slide_numbers
        t_shp, t_txt = _resolve_slide_title_text(slide, allow_top_shape_fallback=(idx in in_place_slide_numbers))
        expected_titles_by_slide[idx] = t_txt
        if not t_txt or (idx > 1 and t_txt.lower().strip(" :：.") in GENERIC_TITLES):
            generic_title_slides.append(idx)

        content_boxes: list[tuple[str, tuple[int, int, int, int]]] = []
        slide_text_parts: list[str] = []
        slide_chart_tokens: list[tuple[float, str]] = []

        for shp in slide.shapes:
            is_ph = getattr(shp, "is_placeholder", False)
            is_meta = is_ph and shp.placeholder_format.type in META_PH_TYPES
            is_title = (t_shp is not None and shp == t_shp) or (is_ph and shp.placeholder_format.type in TITLE_PH_TYPES)
            bx = resolve_shape_bbox(shp, slide.slide_layout, sw, sh)

            if (
                getattr(shp, "has_chart", False)
                or getattr(shp, "has_table", False)
                or shp.shape_type in (MSO_SHAPE_TYPE.GROUP, MSO_SHAPE_TYPE.PICTURE)
                or hasattr(shp, "image")
            ):
                slides_with_visuals.add(idx)

            if not is_meta and bx[2] > 0 and bx[3] > 0:
                content_boxes.append((shp.name, bx))

            _collect_recursive_shape_evidence(
                shp, bx, sw, sh, idx,
                slide_text_parts, slide_chart_tokens, ar_violations, flagged_regions, in_group=False,
            )

            if getattr(shp, "has_text_frame", False) and not is_meta:
                paras: list[tuple[str, int]] = []
                min_pt: float | None = None
                obs_ls: list[float] = []
                obs_sa: list[float] = []
                for p in shp.text_frame.paragraphs:
                    ptxt = p.text.strip()
                    if not ptxt:
                        continue
                    paras.append((ptxt, int(p.level or 0)))
                    slide_text_parts.append(ptxt)
                    if isinstance(p.line_spacing, (int, float)) and 0.8 <= float(p.line_spacing) <= 2.5:
                        obs_ls.append(float(p.line_spacing))
                    if p.space_after is not None:
                        obs_sa.append(float(p.space_after) / EMU_PER_PT)
                    for r in p.runs:
                        if r.font.size is not None:
                            min_pt = float(r.font.size.pt) if min_pt is None else min(min_pt, float(r.font.size.pt))
                if not paras:
                    continue
                is_caption = any(tag in paras[0][0] for tag in CAPTION_BADGE_PREFIXES)
                if min_pt is not None and not is_kept:
                    floor = 19.0 if is_title else (10.0 if (is_caption or idx == 1) else 13.5)
                    if min_pt < floor:
                        msg = f"Slide {idx} '{shp.name}': font {min_pt}pt < {floor}pt"
                        font_floor_violations.append(msg)
                        flagged_regions.append({"slide_number": idx, "check": "font_floor", "bbox_emu": list(bx), "detail": msg})
                eff_pt = min_pt or (23.5 if is_title else (11.0 if is_caption else 16.0))
                eff_ls = (sum(obs_ls) / len(obs_ls)) if obs_ls else 1.22
                eff_sa = (sum(obs_sa) / len(obs_sa)) if obs_sa else 4.0
                req_h = estimate_required_height_emu(paras, bx[2], eff_pt, line_spacing=eff_ls, space_after_pt=eff_sa)
                if req_h > int(bx[3] * 1.12) and not is_kept:
                    msg = f"Slide {idx} '{shp.name}': est_h={req_h} > box_h={bx[3]}"
                    overflow_violations.append(msg)
                    flagged_regions.append({"slide_number": idx, "check": "text_overflow", "bbox_emu": list(bx), "detail": msg})
                if not is_title and not is_caption and idx > 1 and not is_kept:
                    top_lvl = sum(1 for _, lv in paras if lv == 0)
                    if top_lvl > 4 or len(paras) > 6:
                        msg = f"Slide {idx}: bullet density too high (top={top_lvl}, total={len(paras)})"
                        overflow_violations.append(msg)
                        flagged_regions.append({"slide_number": idx, "check": "bullet_density", "bbox_emu": list(bx), "detail": msg})

        chart_values_by_slide[idx] = slide_chart_tokens

        if not is_kept:
            for i in range(len(content_boxes)):
                for j in range(i + 1, len(content_boxes)):
                    ov = _bbox_overlap_ratio(content_boxes[i][1], content_boxes[j][1])
                    if ov > 0.08:
                        msg = f"Slide {idx}: '{content_boxes[i][0]}' overlaps '{content_boxes[j][0]}' ({ov:.0%})"
                        overlap_violations.append(msg)
                        ubx = [
                            min(content_boxes[i][1][0], content_boxes[j][1][0]),
                            min(content_boxes[i][1][1], content_boxes[j][1][1]),
                            max(content_boxes[i][1][0] + content_boxes[i][1][2], content_boxes[j][1][0] + content_boxes[j][1][2]) - min(content_boxes[i][1][0], content_boxes[j][1][0]),
                            max(content_boxes[i][1][1] + content_boxes[i][1][3], content_boxes[j][1][1] + content_boxes[j][1][3]) - min(content_boxes[i][1][1], content_boxes[j][1][1]),
                        ]
                        flagged_regions.append({"slide_number": idx, "check": "shape_overlap", "bbox_emu": ubx, "detail": msg})

        slide_joined = "\n".join(slide_text_parts)
        all_slide_texts.append((idx, slide_joined))

        notes_txt = ""
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            notes_txt = slide.notes_slide.notes_text_frame.text.strip()
        if len(notes_txt) < 25 and not is_kept:
            notes_violations.append(f"Slide {idx}: missing or too short speaker notes ({len(notes_txt)} chars)")
        elif notes_txt and not is_kept:
            jac = compute_text_jaccard(slide_joined, notes_txt)
            rep_bullets = find_repeated_bullet_lines([p for p in slide_text_parts if p != t_txt], notes_txt) if idx > 1 else []
            if jac >= 0.45:
                notes_violations.append(f"Slide {idx}: speaker notes too redundant with slide text (Jaccard={jac:.2f} >= 0.45)")
            elif rep_bullets:
                notes_violations.append(f"Slide {idx}: speaker notes repeat on-slide bullet(s) verbatim: {rep_bullets[:2]}")

    checks["assertion_headline_check"] = {
        "status": "pass" if not generic_title_slides else "fail",
        "passed": len(generic_title_slides) == 0,
        "generic_title_slides": generic_title_slides,
    }
    if generic_title_slides:
        issues.append({"severity": "P1", "check": "assertion_headline_check", "slides": generic_title_slides, "detail": f"Empty or generic titles on slides: {generic_title_slides}"})

    c5_ok = len(overflow_violations) == 0 and len(font_floor_violations) == 0 and len(overlap_violations) == 0
    checks["density_font_floor_and_overflow"] = {
        "status": "pass" if c5_ok else "fail",
        "passed": c5_ok,
        "overflow_or_density_violations": overflow_violations,
        "font_floor_violations": font_floor_violations,
        "shape_overlap_violations": overlap_violations,
    }
    if not c5_ok:
        issues.append({
            "severity": "P1",
            "check": "density_font_floor_and_overflow",
            "detail": f"overflow={overflow_violations}; fonts={font_floor_violations}; overlaps={overlap_violations}",
        })

    checks["figure_aspect_ratio_and_bounds"] = {
        "status": "pass" if not ar_violations else "fail",
        "passed": len(ar_violations) == 0,
        "violations": ar_violations,
    }
    if ar_violations:
        issues.append({"severity": "P1", "check": "figure_aspect_ratio_and_bounds", "detail": "; ".join(ar_violations)})

    # Build strict document registry for Check 7, 8, 9, and 11
    doc_by_lookup_key: dict[str, dict[str, Any]] = {}
    bn_counts: dict[str, int] = {}
    for d in paper_ev.get("documents", []):
        sp = str(d.get("source_path") or "")
        if sp:
            bn = Path(sp).name
            bn_counts[bn] = bn_counts.get(bn, 0) + 1
    for d in paper_ev.get("documents", []):
        did = str(d.get("doc_id") or "")
        sp = str(d.get("source_path") or "")
        dl = str(d.get("doc_label") or "")
        for k in (did, sp, dl):
            if k:
                doc_by_lookup_key[k] = d
        if sp and Path(sp).exists():
            doc_by_lookup_key[str(Path(sp).resolve())] = d
        if sp and bn_counts.get(Path(sp).name, 0) == 1:
            doc_by_lookup_key[Path(sp).name] = d

    # Check 7: Document-scoped Schematic / Prior-Work / Setup-Table attribution guard
    non_empirical_kinds: dict[str, str] = {}
    for vis in list(paper_ev.get("figures", [])) + list(paper_ev.get("tables", [])):
        vkind = str(vis.get("evidence_kind") or "")
        if vkind in ("schematic_conceptual", "prior_work_baseline", "setup_or_taxonomy"):
            for key_id in (str(vis.get("scoped_id") or "").lower(), str(vis.get("id") or "").lower()):
                if key_id:
                    non_empirical_kinds.setdefault(key_id, vkind)

    attribution_errors: list[str] = []
    slide_txt_by_no = dict(all_slide_texts)
    for s_row in ev_map.get("slides", []):
        s_no = int(s_row.get("slide_number") or 0)
        svid = str(s_row.get("scoped_visual_id") or s_row.get("visual_id") or "").lower()
        vid = str(s_row.get("visual_id") or "").lower()
        ek = str(s_row.get("evidence_kind") or "")
        s_txt = slide_txt_by_no.get(s_no, "")
        matched_non_emp = non_empirical_kinds.get(svid) or (non_empirical_kinds.get(vid) if "::" not in svid else None)
        if matched_non_emp:
            if ek == "experimental_data" or "[论文实测数据]" in s_txt or "[Empirical Data]" in s_txt:
                attribution_errors.append(
                    f"Slide {s_no} misattributes '{svid or vid}' ({matched_non_emp}) as empirical measurement data!"
                )
    checks["schematic_vs_empirical_attribution"] = {
        "status": "pass" if not attribution_errors else "fail",
        "passed": len(attribution_errors) == 0,
        "violations": attribution_errors,
    }
    if attribution_errors:
        issues.append({"severity": "P0", "check": "schematic_vs_empirical_attribution", "detail": "; ".join(attribution_errors)})

    # Check 8: Figure/Table ID existence in paper_evidence.json
    phantom_refs: list[str] = []
    if paper_ev and paper_ev.get("status") in ("ok", "partial"):
        valid_fig_nums = {str(f.get("raw_number", "")).lower() for f in paper_ev.get("figures", [])}
        valid_tbl_nums = {str(t.get("raw_number", "")).lower() for t in paper_ev.get("tables", [])}
        for s_no, stxt in all_slide_texts:
            if s_no in kept_slide_numbers:
                continue
            for fm in re.finditer(r"(?:(?<![A-Za-z])(?:Fig(?:ure)?\.?|Scheme|Algorithm)|图|算法)\s*(S?\d+[A-Za-z]?)(?![0-9A-Za-z])", stxt):
                fn = fm.group(1).lower()
                if fn not in valid_fig_nums:
                    phantom_refs.append(f"Slide {s_no} cites non-existent Fig/Scheme '{fm.group(0)}'")
            for tm in re.finditer(r"(?:(?<![A-Za-z])(?:Table|Tab\.?)|表)\s*(S?\d+[A-Za-z]?)(?![0-9A-Za-z])", stxt):
                tn = tm.group(1).lower()
                if tn not in valid_tbl_nums:
                    phantom_refs.append(f"Slide {s_no} cites non-existent Table '{tm.group(0)}'")
    checks["figure_table_id_existence"] = {
        "status": "pass" if not phantom_refs else "fail",
        "passed": len(phantom_refs) == 0,
        "phantom_references": phantom_refs,
    }
    if phantom_refs:
        issues.append({"severity": "P0", "check": "figure_table_id_existence", "detail": "; ".join(phantom_refs)})

    # Check 9: Occurrence-level quantitative number, sign, exponent, unit, metric & chart-data verification!
    checked_numbers_count, unverified_numbers = _verify_slide_numbers_against_occurrences(
        all_slide_texts=all_slide_texts,
        chart_values_by_slide=chart_values_by_slide,
        ev_rows_by_slide=ev_rows_by_slide,
        paper_ev=paper_ev,
        doc_by_lookup_key=doc_by_lookup_key,
        n_slides=n_slides,
        constraints=constraints,
    )
    checks["quantitative_number_and_unit_traceability"] = {
        "status": "pass" if not unverified_numbers else "fail",
        "passed": len(unverified_numbers) == 0,
        "quantitative_tokens_checked": checked_numbers_count,
        "unverified_tokens": unverified_numbers,
    }
    if unverified_numbers:
        issues.append({"severity": "P0", "check": "quantitative_number_and_unit_traceability", "detail": "; ".join(unverified_numbers[:8])})

    # Check 10: Speaker notes completeness & non-redundancy
    checks["speaker_notes_completeness_and_non_redundancy"] = {
        "status": "pass" if not notes_violations else "fail",
        "passed": len(notes_violations) == 0,
        "violations": notes_violations,
    }
    if notes_violations:
        issues.append({"severity": "P1", "check": "speaker_notes_completeness_and_non_redundancy", "detail": "; ".join(notes_violations[:5])})

    # Check 11: Strict per-document evidence map page bounds (rejecting unknown source files!) & speaking-time pacing
    has_known_docs = bool(doc_by_lookup_key)
    mapped_slides = len(ev_map.get("slides", [])) if ev_map else 0
    slides_with_valid_links = 0
    invalid_page_locators: list[str] = []

    for r in ev_map.get("slides", []) if ev_map else []:
        elinks = [e for e in (r.get("evidence_links") or []) if isinstance(e, dict)]
        if elinks:
            page_ok = True
            for e in elinks:
                pg = e.get("page")
                sf = str(e.get("doc_id") or e.get("source_file") or "").strip()
                matched_doc = None
                if sf:
                    sf_res = str(Path(sf).resolve()) if Path(sf).exists() else sf
                    matched_doc = doc_by_lookup_key.get(sf_res) or doc_by_lookup_key.get(sf) or doc_by_lookup_key.get(Path(sf).name)
                if has_known_docs and matched_doc is None:
                    page_ok = False
                    invalid_page_locators.append(f"Slide {r.get('slide_number')}: unknown or ambiguous source_file='{sf}'")
                    continue
                limit = int((matched_doc or {}).get("page_count") or 1) if matched_doc else 9999
                if not _is_real_int(pg) or int(pg) < 1 or (matched_doc and matched_doc.get("status") in ("ok", "partial_scanned") and int(pg) > limit):
                    page_ok = False
                    invalid_page_locators.append(f"Slide {r.get('slide_number')}: invalid page={pg} (limit={limit} for '{sf}')")
            if page_ok:
                slides_with_valid_links += 1

    pacing_ok = True
    pacing_note = "not_constrained"
    req_dur = frozen_c.get("duration_minutes") if frozen_c.get("duration_minutes") is not None else constraints.get("duration_minutes")
    est_dur = ev_map.get("estimated_speaking_minutes") if isinstance(ev_map, dict) else None
    if _is_real_num(req_dur) and float(req_dur) > 0:
        if not _is_real_num(est_dur):
            pacing_ok = False
            pacing_note = f"missing estimated_speaking_minutes for frozen duration={req_dur}m"
        else:
            pacing_ok = (0.80 * float(req_dur)) <= float(est_dur) <= (1.15 * float(req_dur))
            pacing_note = f"estimated={est_dur}m vs requested={req_dur}m ([80%, 115%])"

    c11a_ok = (mapped_slides == n_slides and slides_with_valid_links == n_slides and len(invalid_page_locators) == 0 and pacing_ok)
    checks["evidence_map_completeness"] = {
        "status": "pass" if c11a_ok else "fail",
        "passed": c11a_ok,
        "mapped_slides": f"{mapped_slides}/{n_slides}",
        "slides_with_valid_source_locators": f"{slides_with_valid_links}/{n_slides}",
        "invalid_page_locators": invalid_page_locators,
        "speaking_time_pacing": pacing_note,
    }
    if not c11a_ok:
        issues.append({
            "severity": "P1",
            "check": "evidence_map_completeness",
            "detail": f"mapped={mapped_slides}/{n_slides}, valid_links={slides_with_valid_links}/{n_slides}, bad_locators={invalid_page_locators}, pacing={pacing_note}",
        })

    # Check 11b: Font portability audit (honoring valid master/theme inherited `<a:ea>` declarations!)
    sys_fonts = _discover_system_fonts()
    theme_prof = extract_theme_profile(prs)
    ea_runs = 0
    cjk_runs = 0

    def _check_tf_ea(tf_obj: Any, master_has_ea: bool) -> None:
        nonlocal cjk_runs, ea_runs
        for p in tf_obj.paragraphs:
            for r in p.runs:
                if re.search(r"[\u4e00-\u9fff]", r.text or ""):
                    cjk_runs += 1
                    rPr = r._r.find(qn("a:rPr"))
                    has_run_ea = (rPr is not None and rPr.find(qn("a:ea")) is not None)
                    if has_run_ea or master_has_ea:
                        ea_runs += 1

    def _walk_ea_shapes(shp_iter: Any, master_has_ea: bool) -> None:
        for shp in shp_iter:
            if shp.shape_type == MSO_SHAPE_TYPE.GROUP and hasattr(shp, "shapes"):
                _walk_ea_shapes(shp.shapes, master_has_ea)
            if getattr(shp, "has_text_frame", False):
                _check_tf_ea(shp.text_frame, master_has_ea)
            if getattr(shp, "has_table", False):
                for row in shp.table.rows:
                    for cell in row.cells:
                        if not getattr(cell, "is_spanned", False):
                            _check_tf_ea(cell.text_frame, master_has_ea)

    for idx, slide in enumerate(prs.slides, 1):
        m_ea = _master_declares_ea_font(slide)
        if idx in kept_slide_numbers and m_ea:
            continue
        _walk_ea_shapes(slide.shapes, m_ea)

    c11b_ok = (cjk_runs == 0) or (ea_runs == cjk_runs)
    checks["font_portability_audit"] = {
        "status": "pass" if c11b_ok else "fail",
        "passed": c11b_ok,
        "theme_fonts": theme_prof,
        "cjk_runs_covered_by_run_or_master_ea": f"{ea_runs}/{cjk_runs}",
        "system_fonts_sample_count": len(sys_fonts),
    }
    if not c11b_ok:
        issues.append({
            "severity": "P1",
            "check": "font_portability_audit",
            "detail": f"Missing <a:ea> CJK typeface declaration on {cjk_runs - ea_runs}/{cjk_runs} CJK runs.",
        })

    # Check 12: Rendered PDF/PNG preview verification + Independent Native PDF Span Audit!
    flagged_crops_saved: list[dict[str, Any]] = []
    if render_info is not None:
        c12_previews_ok = (
            bool(render_info.get("pdf_path"))
            and int(render_info.get("pdf_page_count") or 0) == n_slides
            and len(render_info.get("png_paths") or []) == n_slides
            and bool(render_info.get("all_previews_non_blank"))
        )
        native_pdf_p = Path(render_info["native_office_pdf_path"]) if render_info.get("native_office_pdf_path") else None
        native_audit = _audit_native_pdf_document(
            native_pdf_path=native_pdf_p,
            is_native_render=bool(render_info.get("is_native_office_render")),
            office_available=bool(render_info.get("office_renderer_available")),
            expected_slides=n_slides,
            expected_titles=expected_titles_by_slide,
            slides_with_visuals=slides_with_visuals,
            theme_fonts=theme_prof,
        )
        c12_ok = c12_previews_ok and bool(native_audit["passed"])
        checks["preview_artifacts_verified"] = {
            "status": "pass" if c12_ok else "fail",
            "passed": c12_ok,
            "renderer_kind": render_info.get("renderer_kind"),
            "native_render_status": render_info.get("native_render_status"),
            "is_native_office_render": render_info.get("is_native_office_render"),
            "pdf_page_count": render_info.get("pdf_page_count"),
            "png_count": len(render_info.get("png_paths") or []),
            "all_previews_non_blank": render_info.get("all_previews_non_blank"),
            "native_pdf_visual_audit": native_audit,
        }
        if not c12_previews_ok:
            issues.append({"severity": "P1", "check": "preview_artifacts_verified", "detail": "Preview PDF/PNG count mismatch or blank interior slide detected."})
        if not native_audit["passed"]:
            issues.append({
                "severity": "P1",
                "check": "preview_artifacts_verified",
                "detail": (
                    f"Native PDF audit failed: banner_only={native_audit.get('banner_only_pages')}, "
                    f"missing_titles={native_audit.get('missing_title_pages')}, glyph_errors={native_audit.get('tofu_or_glyph_errors')}"
                ),
            })

        # Refresh contact sheet with `[REVIEW]` badges & export flagged region crops when issues touch specific slides!
        png_map = {int(k): Path(v) for k, v in (render_info.get("png_by_slide") or {}).items() if Path(v).is_file()}
        if png_map and render_info.get("png_dir"):
            previews_d = Path(render_info["png_dir"])
            if flagged_regions:
                flagged_crops_saved = _export_flagged_region_crops(
                    png_map, flagged_regions, sw, sh, previews_d / "flagged_crops",
                )
            flagged_slide_nos = {int(fr["slide_number"]) for fr in flagged_regions if fr.get("slide_number")}
            for b_p in native_audit.get("banner_only_pages", []) + native_audit.get("missing_title_pages", []):
                flagged_slide_nos.add(int(b_p))
            if flagged_slide_nos:
                numbered = [(sno, png_map.get(sno)) for sno in range(1, n_slides + 1)]
                _make_contact_sheet(numbered, previews_d / "overview_grid.png", flagged_slides=flagged_slide_nos)

    # Build slide-indexed repair summary for fast local patching
    slide_repair_index: dict[str, list[str]] = {}
    for iss in issues:
        d_txt = str(iss.get("detail") or "")
        matched_snos = [int(m) for m in re.findall(r"Slide\s+(\d+)", d_txt)]
        for s_n in iss.get("slides", []) or matched_snos:
            slide_repair_index.setdefault(f"slide_{int(s_n):02d}", []).append(f"[{iss['check']}] {d_txt[:160]}")

    all_passed = all(v.get("passed", False) for v in checks.values())
    return {
        "passed": all_passed,
        "pptx_path": str(pptx_path),
        "slide_count": n_slides,
        "checks_count": len(checks),
        "checks": checks,
        "issues": issues,
        "flagged_crops": flagged_crops_saved,
        "slide_repair_index": slide_repair_index,
    }


def render_and_audit_pipeline(
    pptx_path: Path,
    output_dir: Path,
    evidence_map_path: Path | None = None,
    paper_evidence_path: Path | None = None,
    template_pptx: Path | None = None,
    constraints: dict[str, Any] | None = None,
    runtime_tools: dict[str, Any] | None = None,
) -> dict[str, Any]:
    render_info = render_pptx_previews(pptx_path, output_dir, runtime_tools=runtime_tools)
    audit_info = audit_deck_and_evidence(
        pptx_path=pptx_path,
        evidence_map_path=evidence_map_path,
        paper_evidence_path=paper_evidence_path,
        template_pptx=template_pptx,
        constraints=constraints,
        render_info=render_info,
    )
    combined = {
        "passed": audit_info["passed"],
        "issues": audit_info["issues"],
        "slide_repair_index": audit_info["slide_repair_index"],
        "flagged_crops": audit_info["flagged_crops"],
        "render_provenance": render_info,
        "audit": audit_info,
    }
    report_path = output_dir / "render_and_audit_report.json"
    report_path.write_text(json.dumps(combined, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    combined["report_path"] = str(report_path)
    return combined


def main() -> int:
    ap = argparse.ArgumentParser(description="Render PDF/PNG previews and audit editable academic PPTX (v3.0)")
    ap.add_argument("--pptx", type=Path, required=True)
    ap.add_argument("--output-dir", type=Path, required=True)
    ap.add_argument("--evidence-map", type=Path, default=None)
    ap.add_argument("--paper-evidence", type=Path, default=None)
    ap.add_argument("--template", type=Path, default=None)
    ap.add_argument("--target-slides", type=int, default=None)
    args = ap.parse_args()

    constraints = {"exact_slide_count": args.target_slides, "frozen": {"exact_slide_count": args.target_slides}} if args.target_slides else {}
    res = render_and_audit_pipeline(
        pptx_path=args.pptx,
        output_dir=args.output_dir,
        evidence_map_path=args.evidence_map,
        paper_evidence_path=args.paper_evidence,
        template_pptx=args.template,
        constraints=constraints,
    )
    print(json.dumps({
        "passed": res["passed"],
        "renderer_kind": res["render_provenance"]["renderer_kind"],
        "native_render_status": res["render_provenance"]["native_render_status"],
        "is_native_office_render": res["render_provenance"]["is_native_office_render"],
        "pdf_path": res["render_provenance"]["pdf_path"],
        "native_office_pdf_path": res["render_provenance"]["native_office_pdf_path"],
        "geometry_preview_pdf_path": res["render_provenance"]["geometry_preview_pdf_path"],
        "png_count": len(res["render_provenance"]["png_paths"]),
        "issues_count": len(res["issues"]),
        "issues": res["issues"],
        "slide_repair_index": res["slide_repair_index"],
        "report_path": res["report_path"],
    }, ensure_ascii=False, indent=2))
    return 0 if res["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
