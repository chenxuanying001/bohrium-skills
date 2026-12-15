#!/usr/bin/env python3
"""7-Gate Target-Ancestry Auditor, Contact-Sheet Builder & PDF Render Verifier (`conformance_auditor.py` v3.0).

Key v3 Upgrades:
1. Target-Template Ancestry Fingerprinting (`Gate 1`): Verifies output masters' theme SHA-256 and
   color maps + layout `partname` graph directly against **`target_template_pptx`** (supporting
   legitimate multi-master dark/light decks while catching wrong-template ancestry).
2. 2D Decorative Obstacle Collision & Wrapped Table Bottom-Row Clipping Audit (`Gate 2` & `Gate 3`):
   Checks slide content against master/layout sidebar logos & banners, enforces WCAG 2.1 contrast
   (`contrast_issues`), and catches squashed/clipped bottom table rows via per-row wrapped cell height.
3. Role/Layout-Scoped Title Alignment (`Gate 5`): Measures title `(left, top)` drift within each
   layout `partname` group so intentional secondary comparison/dark layouts are never falsely penalized.
4. Source-Object Accounting & Two-Sided Quantitative Reconciliation (`Gate 6`): Reconciles every
   `SRC_S*_SHP*` native chart, group, SmartArt, table, and picture + `[min_slides, max_slides]` bounds.
5. Real LibreOffice PDF Text/Span Parity vs Diagnostic Fallback + Numbered Contact Sheet (`Gate 7`):
   Generates `contact_sheet.png` + `flagged_crops/` for 1-call full-deck visual review; verifies
   expected titles, last table rows, and chart axis labels inside unclipped PDF page coordinates.
"""
from __future__ import annotations

import io
import math
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageStat
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from slide_planner import (
    FIG_REF_RE,
    TBL_REF_RE,
    _ngram_jaccard,
    _strip_notes_wrappers,
    contains_cjk,
    estimate_wrapped_lines,
)
from template_inspector import (
    DEMO_TEXT_MARKERS,
    EMU_PER_PT,
    NS,
    _detect_effective_background_hex,
    _import_pymupdf,
    _parse_master_theme,
    _resolve_layout_color_map,
    contains_quant_token_exact,
    discover_installed_fonts,
    hex_to_rgb,
    resolve_placeholder_bbox,
    wcag_contrast_ratio,
)


def find_soffice_binary(resolved_tools: dict[str, Any] | None = None) -> str | None:
    if isinstance(resolved_tools, dict):
        or_entry = resolved_tools.get("office-renderer") or resolved_tools.get("libreoffice")
        if isinstance(or_entry, dict):
            for k in ("executable", "bin", "path", "command"):
                raw_cmd = or_entry.get(k)
                if isinstance(raw_cmd, str) and raw_cmd.strip():
                    tok0 = raw_cmd.strip().split()[0]
                    if Path(tok0).is_file():
                        return tok0
                    w = shutil.which(tok0)
                    if w:
                        return w
    for cmd in ("soffice", "libreoffice"):
        found = shutil.which(cmd)
        if found:
            return found
    for cand in (
        Path("/usr/bin/soffice"),
        Path("/usr/bin/libreoffice"),
        Path("/usr/local/bin/soffice"),
        Path("C:/Program Files/LibreOffice/program/soffice.exe"),
        Path("C:/Program Files (x86)/LibreOffice/program/soffice.exe"),
    ):
        if cand.is_file():
            return str(cand)
    return None


def _load_pil_font(font_path: str | None, size_px: int) -> Any:
    if font_path and Path(font_path).is_file():
        try:
            return ImageFont.truetype(font_path, size=max(10, size_px))
        except Exception:
            pass
    return ImageFont.load_default()


def _wrap_text_for_preview(text: str, max_px: int, font_size_px: int, pil_font: Any = None) -> list[str]:
    limit_px = max(48, max_px - 12)

    def _measure(s: str) -> float:
        if pil_font is not None and hasattr(pil_font, "getlength"):
            try:
                return float(pil_font.getlength(s))
            except Exception:
                pass
        return sum(font_size_px * (1.02 if contains_cjk(c) else 0.56) for c in s)

    lines: list[str] = []
    token_re = re.compile(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]|[A-Za-z0-9±.%°/\-+<>=()\[\]:;,]+|\s+|.")
    for raw_line in (text or "").splitlines():
        cur = ""
        for tok in token_re.findall(raw_line):
            if not cur and tok.isspace():
                continue
            cand = cur + tok
            if cur and _measure(cand) > limit_px:
                lines.append(cur.rstrip())
                cur = "" if tok.isspace() else tok
            else:
                cur = cand
        if cur.strip():
            lines.append(cur.rstrip())
    return lines or [""]


def build_numbered_contact_sheet(
    png_paths: list[str],
    out_sheet_path: Path,
    flagged_slides: dict[int, list[str]] | None = None,
    cols: int = 3,
) -> str | None:
    """Create a numbered multi-slide contact sheet (`#1..#N`) for 1-call full-deck visual review."""
    valid_imgs = [(idx, Path(p)) for idx, p in enumerate(png_paths, start=1) if Path(p).is_file()]
    if not valid_imgs:
        return None
    flagged_slides = flagged_slides or {}
    thumb_w = 560
    with Image.open(valid_imgs[0][1]) as im0:
        ar = im0.height / max(1, im0.width)
    thumb_h = max(260, int(round(thumb_w * ar)))
    pad = 20
    hdr_h = 30
    n = len(valid_imgs)
    n_cols = min(cols, max(1, n))
    n_rows = (n + n_cols - 1) // n_cols

    sheet_w = pad + n_cols * (thumb_w + pad)
    sheet_h = pad + n_rows * (thumb_h + hdr_h + pad)
    sheet = Image.new("RGB", (sheet_w, sheet_h), (241, 245, 249))
    draw = ImageDraw.Draw(sheet)
    font_env = discover_installed_fonts()
    b_font = _load_pil_font(font_env.get("default_cjk_file") or font_env.get("default_latin_file"), 16)

    for pos, (s_no, p_path) in enumerate(valid_imgs):
        r_i, c_i = pos // n_cols, pos % n_cols
        x0 = pad + c_i * (thumb_w + pad)
        y0 = pad + r_i * (thumb_h + hdr_h + pad)
        flags = flagged_slides.get(s_no, [])
        border_c = (220, 38, 38) if flags else (51, 65, 85)
        badge_txt = f"Slide #{s_no}" + (f" [WARN: {', '.join(flags)[:36]}]" if flags else " [OK]")
        draw.text((x0 + 4, y0 + 4), badge_txt, fill=border_c, font=b_font)
        with Image.open(p_path) as sim:
            t_im = sim.convert("RGB").resize((thumb_w, thumb_h), Image.Resampling.LANCZOS)
            sheet.paste(t_im, (x0, y0 + hdr_h))
        draw.rectangle([x0 - 2, y0 + hdr_h - 2, x0 + thumb_w + 1, y0 + hdr_h + thumb_h + 1], outline=border_c, width=3 if flags else 2)

    out_sheet_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_sheet_path, format="PNG")
    return str(out_sheet_path.resolve())


def _render_pure_python_openxml_preview(
    pptx_path: Path,
    pdf_out: Path,
    png_dir: Path,
    template_profile: dict[str, Any] | None = None,
    dpi: int = 160,
) -> dict[str, Any]:
    """Diagnostic OpenXML visual preview fallback rendering multi-series/XY charts, merged tables, and nested groups."""
    prs = Presentation(str(pptx_path))
    sw = int(prs.slide_width)
    sh = int(prs.slide_height)
    px_w = max(640, int(round((sw / 914400.0) * dpi)))
    px_h = max(360, int(round((sh / 914400.0) * dpi)))
    pt_w = sw / EMU_PER_PT
    pt_h = sh / EMU_PER_PT

    font_env = discover_installed_fonts()
    cjk_font_file = font_env.get("default_cjk_file") or font_env.get("default_latin_file")

    png_dir.mkdir(parents=True, exist_ok=True)
    pdf_out.parent.mkdir(parents=True, exist_ok=True)
    fitz = _import_pymupdf()
    pdf_doc = fitz.open()
    png_paths: list[str] = []

    def _emu_to_px_x(v: int) -> int:
        return int(round((v / max(1, sw)) * px_w))

    def _emu_to_px_y(v: int) -> int:
        return int(round((v / max(1, sh)) * px_h))

    series_palette = [(30, 58, 138), (13, 148, 136), (217, 119, 6), (190, 18, 60), (109, 40, 217)]

    for s_idx, slide in enumerate(prs.slides, start=1):
        master = slide.slide_layout.slide_master
        clr_scheme, m_cmap, _, _ = _parse_master_theme(master)
        l_cmap = _resolve_layout_color_map(slide.slide_layout, m_cmap)
        bg_hex = (
            _detect_effective_background_hex(slide, clr_scheme, l_cmap, sw, sh)
            or _detect_effective_background_hex(slide.slide_layout, clr_scheme, l_cmap, sw, sh)
            or _detect_effective_background_hex(master, clr_scheme, m_cmap, sw, sh)
            or clr_scheme.get(l_cmap.get("bg1", "lt1"), "#FFFFFF")
        )
        is_dark_canvas = sum(hex_to_rgb(bg_hex)) < 300
        tx_hex = clr_scheme.get(l_cmap.get("tx1", "dk1"), "#F8FAFC" if is_dark_canvas else "#111827")
        if wcag_contrast_ratio(tx_hex, bg_hex) < 4.5:
            tx_hex = "#F8FAFC" if is_dark_canvas else "#111827"
        accent_hex = clr_scheme.get("accent1", "#2563EB")

        canvas = Image.new("RGB", (px_w, px_h), hex_to_rgb(bg_hex))
        draw = ImageDraw.Draw(canvas)

        for container in (master, slide.slide_layout):
            for mshp in container.shapes:
                if getattr(mshp, "is_placeholder", False):
                    continue
                ml, mt, mw, mh = int(mshp.left or 0), int(mshp.top or 0), int(mshp.width or 0), int(mshp.height or 0)
                if mw >= int(sw * 0.90) and mh >= int(sh * 0.85):
                    continue
                x0, y0, x1, y1 = _emu_to_px_x(ml), _emu_to_px_y(mt), _emu_to_px_x(ml + mw), _emu_to_px_y(mt + mh)
                if x1 > x0 and y1 > y0:
                    if mshp.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(mshp, "image"):
                        try:
                            with Image.open(io.BytesIO(mshp.image.blob)) as lim:
                                canvas.paste(lim.convert("RGB").resize((max(1, x1 - x0), max(1, y1 - y0)), Image.Resampling.LANCZOS), (x0, y0))
                            continue
                        except Exception:
                            pass
                    fill_c = hex_to_rgb(accent_hex)
                    try:
                        srgb = ET.fromstring(mshp._element.xml).find(".//a:srgbClr", NS)
                        if srgb is not None and srgb.attrib.get("val"):
                            fill_c = hex_to_rgb("#" + srgb.attrib["val"])
                    except Exception:
                        pass
                    draw.rectangle([x0, y0, x1, y1], fill=fill_c)

        def _draw_shape_recursive(shp, offset_x: int = 0, offset_y: int = 0, scale_gx: float = 1.0, scale_gy: float = 1.0) -> None:
            if getattr(shp, "is_placeholder", False):
                l, t, w, h = resolve_placeholder_bbox(shp, slide.slide_layout, master, sw, sh)
            else:
                l, t, w, h = int(shp.left or 0), int(shp.top or 0), int(shp.width or 0), int(shp.height or 0)
            l = int(round(offset_x + l * scale_gx))
            t = int(round(offset_y + t * scale_gy))
            w = int(round(w * scale_gx))
            h = int(round(h * scale_gy))

            if shp.shape_type == MSO_SHAPE_TYPE.GROUP:
                g_xml = ET.fromstring(shp._element.xml)
                ch_off = g_xml.find(".//p:grpSpPr/a:xfrm/a:chOff", NS)
                ch_ext = g_xml.find(".//p:grpSpPr/a:xfrm/a:chExt", NS)
                cox = int(ch_off.attrib.get("x", "0")) if ch_off is not None else l
                coy = int(ch_off.attrib.get("y", "0")) if ch_off is not None else t
                ccx = max(1, int(ch_ext.attrib.get("cx", str(max(1, w))))) if ch_ext is not None else max(1, w)
                ccy = max(1, int(ch_ext.attrib.get("cy", str(max(1, h))))) if ch_ext is not None else max(1, h)
                nsx = w / ccx
                nsy = h / ccy
                for child_s in shp.shapes:
                    _draw_shape_recursive(child_s, int(round(l - cox * nsx)), int(round(t - coy * nsy)), nsx, nsy)
                return

            x0, y0 = max(0, _emu_to_px_x(l)), max(0, _emu_to_px_y(t))
            x1, y1 = min(px_w, _emu_to_px_x(l + w)), min(px_h, _emu_to_px_y(t + h))
            if "cxnSp" in str(shp._element.tag):
                if x1 > x0 or y1 > y0:
                    draw.line([x0, y0, x1, y1], fill=hex_to_rgb(accent_hex), width=3)
                    draw.polygon([(x1, y1), (max(0, x1 - 7), max(0, y1 - 4)), (max(0, x1 - 7), min(px_h, y1 + 4))], fill=hex_to_rgb(accent_hex))
                return
            if x1 <= x0 or y1 <= y0:
                return

            if shp.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(shp, "image"):
                try:
                    with Image.open(io.BytesIO(shp.image.blob)) as im:
                        cl_f = float(getattr(shp, "crop_left", 0.0) or 0.0)
                        ct_f = float(getattr(shp, "crop_top", 0.0) or 0.0)
                        cr_f = float(getattr(shp, "crop_right", 0.0) or 0.0)
                        cb_f = float(getattr(shp, "crop_bottom", 0.0) or 0.0)
                        im_rgb = im.convert("RGB")
                        if cl_f or ct_f or cr_f or cb_f:
                            iw, ih = im_rgb.size
                            im_rgb = im_rgb.crop((
                                int(iw * cl_f), int(ih * ct_f),
                                max(int(iw * cl_f) + 1, int(iw * (1.0 - cr_f))),
                                max(int(ih * ct_f) + 1, int(ih * (1.0 - cb_f))),
                            ))
                        rot = float(getattr(shp, "rotation", 0.0) or 0.0)
                        if abs(rot) > 0.5:
                            im_rgb = im_rgb.rotate(-rot, expand=True)
                        im_rgb = im_rgb.resize((max(1, x1 - x0), max(1, y1 - y0)), Image.Resampling.LANCZOS)
                        canvas.paste(im_rgb, (x0, y0))
                except Exception:
                    draw.rectangle([x0, y0, x1, y1], outline=hex_to_rgb(accent_hex), width=2)
                return

            if getattr(shp, "has_chart", False):
                draw.rectangle([x0, y0, x1, y1], outline=hex_to_rgb(accent_hex), width=2)
                c_font = _load_pil_font(cjk_font_file, max(11, int(round(11.5 * dpi / 72.0))))
                try:
                    c_xml = ET.fromstring(shp.chart._element.xml)
                    titles = [" ".join("".join(tl.itertext()).split()) for tl in c_xml.findall(".//c:title", NS) if "".join(tl.itertext()).strip()]
                    if titles:
                        draw.text((x0 + 10, y0 + 6), titles[0][:56], fill=hex_to_rgb(tx_hex), font=c_font)
                    if len(titles) >= 2:
                        draw.text((x0 + (x1 - x0) // 3, y1 - 20), titles[1][:40], fill=hex_to_rgb(tx_hex), font=c_font)
                    pa_el = c_xml.find(".//c:plotArea", NS)
                    plot_y0, plot_y1 = y0 + 30, max(y0 + 50, y1 - 24)
                    all_ys = []
                    parsed_sers = []
                    if pa_el is not None:
                        for plot_child in list(pa_el):
                            ptag = plot_child.tag.split("}")[-1]
                            if not ptag.endswith("Chart"):
                                continue
                            is_line_or_scat = any(k in ptag for k in ("lineChart", "scatterChart"))
                            for s_el in plot_child.findall("c:ser", NS):
                                y_c = (
                                    s_el.find(".//c:yVal//c:numCache", NS)
                                    or s_el.find(".//c:yVal//c:numLit", NS)
                                    or s_el.find(".//c:val//c:numCache", NS)
                                    or s_el.find(".//c:val//c:numLit", NS)
                                )
                                pts = []
                                if y_c is not None:
                                    for pt in y_c.findall("c:pt", NS):
                                        v_el = pt.find("c:v", NS)
                                        if v_el is not None and v_el.text is not None:
                                            try:
                                                fv = float(v_el.text)
                                                pts.append((int(pt.attrib.get("idx", "0")), fv))
                                                all_ys.append(fv)
                                            except ValueError:
                                                pass
                                parsed_sers.append((pts, is_line_or_scat))
                    ymax = max(1e-6, max(all_ys) if all_ys else 1.0)
                    n_s = max(1, len(parsed_sers))
                    for s_i, (pts, is_line) in enumerate(parsed_sers):
                        if not pts:
                            continue
                        col_c = series_palette[s_i % len(series_palette)]
                        max_idx = max(p[0] for p in pts) + 1
                        step_x = max(14, (x1 - x0 - 32) // max(1, max_idx))
                        if is_line:
                            poly = []
                            for pidx, pv in pts:
                                px_p = x0 + 20 + pidx * step_x
                                py_p = plot_y1 - int(round((max(0.0, pv) / ymax) * (plot_y1 - plot_y0)))
                                poly.append((px_p, py_p))
                                draw.ellipse([px_p - 4, py_p - 4, px_p + 4, py_p + 4], fill=col_c)
                            if len(poly) >= 2:
                                draw.line(poly, fill=col_c, width=3)
                        else:
                            bw_b = max(6, (step_x - 6) // n_s)
                            for pidx, pv in pts:
                                bx0 = x0 + 16 + pidx * step_x + s_i * bw_b
                                bh_p = int(round((max(0.0, pv) / ymax) * (plot_y1 - plot_y0)))
                                draw.rectangle([bx0, plot_y1 - bh_p, bx0 + bw_b, plot_y1], fill=col_c)
                except Exception:
                    pass
                return

            if getattr(shp, "has_table", False):
                tbl = shp.table
                rows = tbl.rows
                n_r = max(1, len(rows))
                n_c = max(1, len(tbl.columns))
                col_ws_emu = [int(c.width or 1) for c in tbl.columns]
                tot_cw = max(1, sum(col_ws_emu))
                col_x_px = [x0]
                for cw_e in col_ws_emu:
                    col_x_px.append(min(x1, col_x_px[-1] + max(18, int(round((x1 - x0) * (cw_e / tot_cw))))))
                col_x_px[-1] = x1

                row_hs_emu = [int(r.height or 1) for r in rows]
                tot_rh = max(1, sum(row_hs_emu))
                row_y_px = [y0]
                for rh_e in row_hs_emu:
                    row_y_px.append(min(y1, row_y_px[-1] + max(14, int(round((y1 - y0) * (rh_e / tot_rh))))))
                row_y_px[-1] = y1

                t_font = _load_pil_font(cjk_font_file, max(11, int(round(12.0 * dpi / 72.0))))
                outline_c = (71, 85, 105) if is_dark_canvas else (180, 190, 200)

                for ri, row in enumerate(rows):
                    if ri == 0:
                        bg_row = hex_to_rgb(accent_hex)
                        fg_row = (255, 255, 255) if sum(bg_row) < 520 else (17, 24, 39)
                    elif is_dark_canvas:
                        bg_row = (30, 41, 59) if ri % 2 == 0 else (15, 23, 42)
                        fg_row = hex_to_rgb(tx_hex)
                    else:
                        bg_row = (240, 244, 248) if ri % 2 == 0 else (255, 255, 255)
                        fg_row = (17, 24, 39)
                    for ci, cell in enumerate(row.cells):
                        if getattr(cell, "is_spanned", False):
                            continue
                        rs = int(getattr(cell, "span_height", 1) or 1) if getattr(cell, "is_merge_origin", False) else 1
                        cs = int(getattr(cell, "span_width", 1) or 1) if getattr(cell, "is_merge_origin", False) else 1
                        cx0, cx1 = col_x_px[ci], col_x_px[min(n_c, ci + cs)]
                        ry0, ry1 = row_y_px[ri], row_y_px[min(n_r, ri + rs)]
                        draw.rectangle([cx0, ry0, cx1, ry1], fill=bg_row, outline=outline_c, width=1)
                        ctxt = " ".join(cell.text.strip().split())
                        if ctxt:
                            c_lines = _wrap_text_for_preview(ctxt, max(20, (cx1 - cx0) - 8), max(11, int(round(12.0 * dpi / 72.0))), pil_font=t_font)
                            for cl_i, cl_txt in enumerate(c_lines):
                                if ry0 + 3 + (cl_i + 1) * 14 > ry1 + 3:
                                    break
                                draw.text((cx0 + 5, ry0 + 3 + cl_i * 14), cl_txt, fill=fg_row, font=t_font)
                return

            # Autoshape background fill if non-placeholder shape
            if not getattr(shp, "is_placeholder", False):
                try:
                    sp_pr = ET.fromstring(shp._element.xml).find("p:spPr", NS)
                    f_hex = _extract_shape_fill(sp_pr, clr_scheme, l_cmap)
                    if f_hex:
                        draw.rectangle([x0, y0, x1, y1], fill=hex_to_rgb(f_hex), outline=hex_to_rgb(accent_hex), width=1)
                except Exception:
                    pass

            if getattr(shp, "has_text_frame", False):
                tf = shp.text_frame
                if not tf.text.strip():
                    return
                cur_y = y0 + 4
                for p_idx, para in enumerate(tf.paragraphs):
                    ptxt = para.text.strip()
                    if not ptxt:
                        continue
                    pt_sz = 16.0
                    is_bold = False
                    fg_rgb = hex_to_rgb(tx_hex)
                    for run in para.runs:
                        if run.font and run.font.size:
                            pt_sz = run.font.size.pt
                        if run.font and run.font.bold:
                            is_bold = True
                        try:
                            srgb = ET.fromstring(run._r.xml).find(".//a:srgbClr", NS)
                            if srgb is not None and srgb.attrib.get("val"):
                                fg_rgb = hex_to_rgb("#" + srgb.attrib["val"])
                        except Exception:
                            pass
                        break
                    px_sz = max(11, int(round(pt_sz * dpi / 72.0)))
                    p_font = _load_pil_font(cjk_font_file, px_sz)
                    indent_px = int(para.level or 0) * int(18 * dpi / 72.0)
                    is_ph = getattr(shp, "is_placeholder", False)
                    pht = int(shp.placeholder_format.type) if is_ph else 0
                    disp_txt = ptxt
                    if pht in {2, 7} and not disp_txt.startswith(("•", "–", "-")):
                        disp_txt = ("• " if int(para.level or 0) == 0 else "– ") + disp_txt
                    wrapped = _wrap_text_for_preview(disp_txt, max(48, (x1 - x0) - indent_px), px_sz, pil_font=p_font)
                    if p_idx > 0:
                        cur_y += max(3, int(4 * dpi / 72.0))
                    for ln in wrapped:
                        if cur_y + px_sz > y1 + 6:
                            break
                        draw.text((x0 + 5 + indent_px, cur_y), ln, fill=fg_rgb, font=p_font)
                        if is_bold:
                            draw.text((x0 + 6 + indent_px, cur_y), ln, fill=fg_rgb, font=p_font)
                        cur_y += int(round(px_sz * 1.24))

        for shp in slide.shapes:
            _draw_shape_recursive(shp)

        png_p = png_dir / f"slide_{s_idx:02d}.png"
        canvas.save(png_p, format="PNG")
        png_paths.append(str(png_p.resolve()))

        page = pdf_doc.new_page(width=pt_w, height=pt_h)
        buf = io.BytesIO()
        canvas.save(buf, format="PNG")
        page.insert_image(fitz.Rect(0, 0, pt_w, pt_h), stream=buf.getvalue())

    pdf_doc.save(str(pdf_out))
    pdf_doc.close()

    return {
        "renderer_backend": "diagnostic_openxml_pillow_fallback",
        "soffice_used": False,
        "diagnostic_preview_only": True,
        "rendered_pdf": str(pdf_out.resolve()),
        "preview_pngs": png_paths,
        "pdf_page_count": len(png_paths),
        "pdf_page_texts": [],
        "font_substitutions_in_pdf": [],
        "fallback_reason": "LibreOffice (soffice) binary not installed on host; generated diagnostic visual preview.",
    }


def _extract_shape_fill(sp_pr_node: ET.Element | None, clr_scheme: dict[str, str], clr_map: dict[str, str]) -> str | None:
    if sp_pr_node is None or sp_pr_node.find("a:noFill", NS) is not None:
        return None
    sf = sp_pr_node.find("a:solidFill", NS)
    if sf is None:
        return None
    srgb = sf.find("a:srgbClr", NS)
    if srgb is not None and srgb.attrib.get("val"):
        return "#" + srgb.attrib["val"].upper()
    sch = sf.find("a:schemeClr", NS)
    if sch is not None and sch.attrib.get("val"):
        key = clr_map.get(sch.attrib["val"], sch.attrib["val"])
        return clr_scheme.get(key)
    return None


def render_pptx_to_pdf_and_pngs(
    pptx_path: Path,
    pdf_out: Path,
    png_dir: Path,
    template_profile: dict[str, Any] | None = None,
    dpi: int = 180,
    resolved_tools: dict[str, Any] | None = None,
    soffice_timeout_sec: int = 60,
) -> dict[str, Any]:
    """Export `.pptx` -> `.pdf` -> per-slide `.png` using `office-renderer` / `soffice` (60s cap), else diagnostic fallback."""
    soffice_bin = find_soffice_binary(resolved_tools)
    png_dir.mkdir(parents=True, exist_ok=True)
    for old_png in png_dir.glob("slide_*.png"):
        try:
            old_png.unlink()
        except OSError:
            pass
    pdf_out.parent.mkdir(parents=True, exist_ok=True)
    soffice_failure_reason: str | None = None

    if soffice_bin:
        try:
            with tempfile.TemporaryDirectory(prefix="lo_prof_") as tmp_prof:
                prof_uri = Path(tmp_prof).resolve().as_uri()
                out_tmp_dir = Path(tmp_prof) / "pdf_out"
                out_tmp_dir.mkdir(parents=True, exist_ok=True)
                cmd = [
                    soffice_bin,
                    "--headless",
                    "--norestore",
                    "--nolockcheck",
                    f"-env:UserInstallation={prof_uri}",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    str(out_tmp_dir),
                    str(pptx_path.resolve()),
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=soffice_timeout_sec, check=False)
                cand_pdf = out_tmp_dir / f"{pptx_path.stem}.pdf"
                if proc.returncode == 0 and cand_pdf.is_file():
                    shutil.copy2(cand_pdf, pdf_out)
                    fitz = _import_pymupdf()
                    doc = fitz.open(str(pdf_out))
                    png_paths: list[str] = []
                    pdf_fonts: set[str] = set()
                    pdf_images_per_page: list[int] = []
                    pdf_drawings_per_page: list[int] = []
                    pdf_page_texts: list[str] = []
                    pdf_clipped_text_spans: list[dict[str, Any]] = []
                    tofu_pages: list[int] = []

                    for p_i in range(len(doc)):
                        page = doc[p_i]
                        pw_pt, ph_pt = float(page.rect.width), float(page.rect.height)
                        pix = page.get_pixmap(dpi=dpi, alpha=False)
                        out_png = png_dir / f"slide_{p_i + 1:02d}.png"
                        pix.save(str(out_png))
                        png_paths.append(str(out_png.resolve()))
                        for f_item in page.get_fonts():
                            if len(f_item) > 3 and f_item[3]:
                                pdf_fonts.add(str(f_item[3]).split("+")[-1])
                        pdf_images_per_page.append(len(page.get_images(full=True)))
                        pdf_drawings_per_page.append(len(page.get_drawings() or []))

                        ptxt = page.get_text("text") or ""
                        pdf_page_texts.append(" ".join(ptxt.split()))
                        if "\ufffd" in ptxt or "□" in ptxt:
                            tofu_pages.append(p_i + 1)

                        # Inspect text span coordinates to catch bottom/right page-edge clipping!
                        try:
                            tdict = page.get_text("dict") or {}
                            for blk in tdict.get("blocks", []):
                                for line in blk.get("lines", []):
                                    for sp in line.get("spans", []):
                                        st = (sp.get("text") or "").strip()
                                        sbb = sp.get("bbox")
                                        if st and sbb and len(sbb) == 4:
                                            if float(sbb[3]) > ph_pt + 2.0 or float(sbb[2]) > pw_pt + 4.0 or float(sbb[1]) < -2.0:
                                                pdf_clipped_text_spans.append({
                                                    "page": p_i + 1,
                                                    "text": st[:48],
                                                    "bbox": [round(float(x), 1) for x in sbb],
                                                })
                        except Exception:
                            pass

                    page_count = len(doc)
                    doc.close()
                    return {
                        "renderer_backend": "libreoffice_soffice_headless",
                        "soffice_used": True,
                        "diagnostic_preview_only": False,
                        "soffice_binary": soffice_bin,
                        "rendered_pdf": str(pdf_out.resolve()),
                        "preview_pngs": png_paths,
                        "pdf_page_count": page_count,
                        "pdf_embedded_fonts": sorted(pdf_fonts),
                        "pdf_images_per_page": pdf_images_per_page,
                        "pdf_drawings_per_page": pdf_drawings_per_page,
                        "pdf_page_texts": pdf_page_texts,
                        "pdf_clipped_text_spans": pdf_clipped_text_spans,
                        "tofu_replacement_pages": tofu_pages,
                    }
                soffice_failure_reason = f"soffice exited with code {proc.returncode}: {(proc.stderr or '')[:180]}"
        except Exception as exc:
            soffice_failure_reason = f"soffice invocation failed: {exc}"

    fb = _render_pure_python_openxml_preview(pptx_path, pdf_out, png_dir, template_profile, dpi=min(dpi, 160))
    if soffice_failure_reason:
        fb["fallback_reason"] = soffice_failure_reason
    return fb


def _boxes_overlap_ratio(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax0, ay0, aw, ah = a
    bx0, by0, bw, bh = b
    ix = max(0, min(ax0 + aw, bx0 + bw) - max(ax0, bx0))
    iy = max(0, min(ay0 + ah, by0 + bh) - max(ay0, by0))
    inter = ix * iy
    if inter <= 0:
        return 0.0
    return inter / max(1, min(aw * ah, bw * bh))


def audit_adapted_presentation(
    pptx_path: Path,
    template_path: Path,
    slide_plan: dict[str, Any] | None,
    render_info: dict[str, Any],
    adapt_manifest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run all 7 objective conformance gates + generate `contact_sheet.png` and `flagged_crops/`."""
    prs = Presentation(str(pptx_path))
    tpl_prs = Presentation(str(template_path))

    sw = int(prs.slide_width)
    sh = int(prs.slide_height)
    tpl_sw = int(tpl_prs.slide_width)
    tpl_sh = int(tpl_prs.slide_height)
    n_slides = len(prs.slides)

    # Gate 1: Compare full target template master/theme/layout fingerprints!
    tpl_master_themes: dict[str, tuple[dict[str, str], str]] = {}
    tpl_layout_partnames: set[str] = set()
    for tm in tpl_prs.slide_masters:
        t_clr, _, _, t_sha = _parse_master_theme(tm)
        tpl_master_themes[str(tm.part.partname)] = (t_clr, t_sha)
        for tl in tm.slide_layouts:
            tpl_layout_partnames.add(str(tl.part.partname))

    out_masters_valid = True
    for om in prs.slide_masters:
        om_pn = str(om.part.partname)
        o_clr, _, _, o_sha = _parse_master_theme(om)
        if om_pn not in tpl_master_themes:
            out_masters_valid = False
        else:
            ref_clr, ref_sha = tpl_master_themes[om_pn]
            if ref_sha and o_sha != ref_sha:
                out_masters_valid = False
            elif o_clr != ref_clr:
                out_masters_valid = False

    master_linked_slides = 0
    inherited_ph_slides = 0
    demo_leak_issues: list[str] = []
    out_of_bounds_issues: list[str] = []
    collision_issues: list[str] = []
    tiny_font_issues: list[str] = []
    overflow_issues: list[str] = []
    contrast_issues: list[str] = []
    missing_ea_font_issues: list[str] = []
    aspect_ratio_issues: list[str] = []
    citation_issues: list[str] = []

    title_positions_by_layout: dict[str, list[tuple[int, int]]] = {}
    footer_present_count = 0
    pagenum_present_count = 0
    latin_fonts_used: set[str] = set()
    ea_fonts_used: set[str] = set()
    max_ar_delta = 0.0
    total_pictures = 0
    pptx_pics_per_slide: list[int] = []

    missing_evidence_slides: list[int] = []
    dropped_quant_tokens: list[dict[str, Any]] = []
    omitted_planned_items: list[dict[str, Any]] = []
    notes_issues: list[str] = []
    pdf_missing_text_issues: list[str] = []
    flagged_slides_map: dict[int, list[str]] = {}

    plan_slides = (slide_plan or {}).get("slides", [])
    plan_constraints = (slide_plan or {}).get("constraints", {})
    pdf_page_texts = render_info.get("pdf_page_texts", [])

    for idx, slide in enumerate(prs.slides, start=1):
        lay = slide.slide_layout
        mst = lay.slide_master
        lay_pn = str(lay.part.partname)
        mst_pn = str(mst.part.partname)
        if mst_pn in tpl_master_themes and lay_pn in tpl_layout_partnames:
            master_linked_slides += 1
        if len(list(slide.placeholders)) > 0:
            inherited_ph_slides += 1

        clr_scheme, m_cmap, _, _ = _parse_master_theme(mst)
        l_cmap = _resolve_layout_color_map(lay, m_cmap)
        eff_bg_hex = (
            _detect_effective_background_hex(slide, clr_scheme, l_cmap, sw, sh)
            or _detect_effective_background_hex(lay, clr_scheme, l_cmap, sw, sh)
            or _detect_effective_background_hex(mst, clr_scheme, m_cmap, sw, sh)
            or clr_scheme.get(l_cmap.get("bg1", "lt1"), "#FFFFFF")
        )

        # Collect non-background decorative obstacles (sidebar logos, badges) on master/layout
        decorative_boxes: list[tuple[str, tuple[int, int, int, int]]] = []
        for sc_lbl, cont in (("master", mst), ("layout", lay)):
            for dshp in cont.shapes:
                if getattr(dshp, "is_placeholder", False):
                    continue
                dl, dt, dw, dh = int(dshp.left or 0), int(dshp.top or 0), int(dshp.width or 0), int(dshp.height or 0)
                if getattr(dshp, "has_text_frame", False):
                    dtxt = dshp.text_frame.text.strip().lower()
                    if dtxt and any(dm in dtxt for dm in DEMO_TEXT_MARKERS):
                        demo_leak_issues.append(f"Slide {idx} inherits uncleaned demo textbox '{sc_lbl}:{dshp.name}'")
                if dw >= int(sw * 0.88) and dh >= int(sh * 0.80):
                    continue
                # Sidebar / corner logos (narrower than full banners) checked for text/table collision
                if dw > 0 and dh > 0 and dw <= int(sw * 0.25) and dt > int(sh * 0.14) and (dt + dh) < int(sh * 0.90):
                    decorative_boxes.append((f"{sc_lbl}:{dshp.name}", (dl, dt, dw, dh)))

        content_boxes: list[tuple[str, tuple[int, int, int, int]]] = []
        slide_text_parts: list[str] = []
        bullet_text_parts: list[str] = []
        expected_pdf_anchors: list[str] = []
        slide_pic_count = 0
        slide_chart_count = 0
        slide_group_count = 0
        slide_table_rows: list[int] = []
        has_footer = False
        has_pagenum = False
        recorded_title_for_slide = False
        is_section_divider = (
            idx <= len(plan_slides) and plan_slides[idx - 1].get("layout_role") in {"section_header", "cover"}
        ) or (idx == 1)

        for shp in slide.shapes:
            is_ph = getattr(shp, "is_placeholder", False)
            pht = int(shp.placeholder_format.type) if is_ph else 0
            if is_ph:
                l, t, w, h = resolve_placeholder_bbox(shp, lay, mst, sw, sh)
            else:
                l, t, w, h = int(shp.left or 0), int(shp.top or 0), int(shp.width or 0), int(shp.height or 0)

            tol = int(2 * EMU_PER_PT)
            if l < -tol or t < -tol or (l + w) > (sw + tol) or (t + h) > (sh + tol):
                out_of_bounds_issues.append(f"Slide {idx} shape '{shp.name}' out of canvas bounds ({l},{t},{w},{h})")
                flagged_slides_map.setdefault(idx, []).append("out_of_bounds")

            is_full_bg = (w >= int(sw * 0.90) and h >= int(sh * 0.85))
            if not is_full_bg and w > 0 and h > 0:
                content_boxes.append((shp.name, (l, t, w, h)))

            if shp.shape_type == MSO_SHAPE_TYPE.GROUP:
                slide_group_count += 1
                g_xml = ET.fromstring(shp._element.xml)
                for t_el in g_xml.findall(".//a:t", NS):
                    if t_el.text and t_el.text.strip():
                        slide_text_parts.append(t_el.text.strip())
                continue

            if shp.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(shp, "image"):
                total_pictures += 1
                slide_pic_count += 1
                try:
                    with Image.open(io.BytesIO(shp.image.blob)) as im:
                        px_w, px_h = im.size
                    cl_f = float(getattr(shp, "crop_left", 0.0) or 0.0)
                    ct_f = float(getattr(shp, "crop_top", 0.0) or 0.0)
                    cr_f = float(getattr(shp, "crop_right", 0.0) or 0.0)
                    cb_f = float(getattr(shp, "crop_bottom", 0.0) or 0.0)
                    vis_w = max(1.0, px_w * max(0.05, 1.0 - cl_f - cr_f))
                    vis_h = max(1.0, px_h * max(0.05, 1.0 - ct_f - cb_f))
                    src_ar = vis_w / vis_h
                    disp_ar = w / max(1, h)
                    delta = abs(disp_ar - src_ar) / max(1e-6, src_ar)
                    max_ar_delta = max(max_ar_delta, delta)
                    if delta >= 0.01:
                        aspect_ratio_issues.append(f"Slide {idx} picture '{shp.name}' distorted by {delta:.2%}")
                        flagged_slides_map.setdefault(idx, []).append("img_distortion")
                except Exception as exc:
                    aspect_ratio_issues.append(f"Slide {idx} picture unreadable: {exc}")
                continue

            if getattr(shp, "has_chart", False):
                slide_chart_count += 1
                flagged_slides_map.setdefault(idx, []).append("chart_axes_review")
                try:
                    c_xml = ET.fromstring(shp.chart._element.xml)
                    for t_el in c_xml.findall(".//a:t", NS):
                        if t_el.text and t_el.text.strip():
                            slide_text_parts.append(t_el.text.strip())
                            expected_pdf_anchors.append(t_el.text.strip()[:24])
                    for v_el in c_xml.findall(".//c:v", NS):
                        if v_el.text and v_el.text.strip():
                            slide_text_parts.append(v_el.text.strip())
                except Exception:
                    pass
                continue

            if getattr(shp, "has_table", False):
                tbl = shp.table
                n_r = len(tbl.rows)
                n_c = len(tbl.columns)
                slide_table_rows.append(n_r)
                if n_r >= 7:
                    flagged_slides_map.setdefault(idx, []).append("dense_table")
                col_ws_pt = [max(20.0, int(c.width or 1) / EMU_PER_PT - 8.0) for c in tbl.columns]
                req_tbl_h_pt = 0.0
                last_row_anchor = ""

                for r_i, row in enumerate(tbl.rows):
                    max_ln_r = 1
                    for c_i, cell in enumerate(row.cells):
                        if getattr(cell, "is_spanned", False):
                            continue
                        ct = " ".join(cell.text.strip().split())
                        if ct:
                            slide_text_parts.append(ct)
                            if r_i == n_r - 1 and not last_row_anchor:
                                last_row_anchor = ct[:24]
                        cs = int(getattr(cell, "span_width", 1) or 1) if getattr(cell, "is_merge_origin", False) else 1
                        rs = int(getattr(cell, "span_height", 1) or 1) if getattr(cell, "is_merge_origin", False) else 1
                        span_w = sum(col_ws_pt[c_i:min(n_c, c_i + cs)])
                        cell_pt = 12.0
                        for p in cell.text_frame.paragraphs:
                            for r in p.runs:
                                if r.font and r.font.size:
                                    cell_pt = r.font.size.pt
                                    if cell_pt < 11.95:
                                        tiny_font_issues.append(f"Slide {idx} table font {cell_pt:.1f}pt < 12.0pt")
                        if ct:
                            lns = estimate_wrapped_lines(ct, max(18.0, span_w), cell_pt)
                            max_ln_r = max(max_ln_r, (lns + rs - 1) // max(1, rs))
                    req_tbl_h_pt += max_ln_r * (12.0 * 1.20) + 5.0

                if last_row_anchor:
                    expected_pdf_anchors.append(last_row_anchor)
                # Detect bottom-row clipping when wrapped cell height exceeds box or pushes past slide bottom!
                box_h_pt = h / EMU_PER_PT
                slide_h_pt = sh / EMU_PER_PT
                top_pt = t / EMU_PER_PT
                if req_tbl_h_pt > box_h_pt * 1.12 + 8.0 or (top_pt + req_tbl_h_pt) > slide_h_pt - 14.0:
                    overflow_issues.append(
                        f"Slide {idx} table bottom rows clipped/overflowed: wrapped height {req_tbl_h_pt:.1f}pt vs box {box_h_pt:.1f}pt (bottom={top_pt + req_tbl_h_pt:.1f}pt / canvas={slide_h_pt:.1f}pt)"
                    )
                    flagged_slides_map.setdefault(idx, []).append("table_row_clipped")
                continue

            if getattr(shp, "has_text_frame", False):
                tf = shp.text_frame
                txt = tf.text.strip()
                if not txt:
                    continue
                if any(dm in txt.lower() for dm in DEMO_TEXT_MARKERS):
                    demo_leak_issues.append(f"Slide {idx} shape '{shp.name}' contains demo placeholder text")
                slide_text_parts.append(txt)
                is_bottom_strip = (
                    (shp.name in {"FooterSlot", "SlideNumberSlot"})
                    or pht in {13, 15, 16}
                    or (t >= int(sh * 0.86) and h <= int(34 * EMU_PER_PT))
                )
                is_caption_box = (
                    shp.name.startswith("Caption_")
                    or (h <= int(48 * EMU_PER_PT) and ("Figure " in txt or "图 " in txt or "Table " in txt or "表 " in txt))
                )
                is_title_box = pht in {1, 3} or shp.name == "SynthesizedTitleSlot" or (t < int(sh * 0.18) and w >= int(sw * 0.40) and not recorded_title_for_slide)

                if is_title_box:
                    expected_pdf_anchors.append(" ".join(txt.split())[:28])

                if idx > 1:
                    if not is_section_divider and is_title_box and not recorded_title_for_slide:
                        title_positions_by_layout.setdefault(lay_pn, []).append((l, t))
                        recorded_title_for_slide = True
                    if pht == 15 or shp.name == "FooterSlot" or (is_bottom_strip and l < int(sw * 0.45) and pht != 13):
                        has_footer = True
                    has_fld_slidenum = ("slidenum" in shp._element.xml)
                    if pht == 13 or shp.name == "SlideNumberSlot" or has_fld_slidenum or (is_bottom_strip and (any(ch.isdigit() for ch in txt) or "‹#›" in txt)):
                        has_pagenum = True

                if pht in {2, 7} or (not is_bottom_strip and not is_caption_box and not is_title_box and pht not in {4, 13, 15, 16}):
                    bullet_text_parts.append(txt)

                est_h_pt = 0.0
                w_pt = max(36.0, w / EMU_PER_PT - 10.0)
                h_pt = max(14.0, h / EMU_PER_PT)
                floor_pt = 10.0 if (is_bottom_strip or is_caption_box) else (20.0 if is_title_box else 14.0)

                for p_i, para in enumerate(tf.paragraphs):
                    ptxt = para.text.strip()
                    if not ptxt:
                        continue
                    max_run_pt = 16.0
                    min_run_pt = None
                    for r in para.runs:
                        if not (r.text or "").strip():
                            continue
                        is_bold_r = bool(r.font and r.font.bold)
                        if r.font and r.font.size:
                            rpt = r.font.size.pt
                            max_run_pt = max(max_run_pt, rpt) if min_run_pt is not None else rpt
                            min_run_pt = rpt if min_run_pt is None else min(min_run_pt, rpt)
                        try:
                            r_xml = ET.fromstring(r._r.xml)
                            lat_el = r_xml.find(".//a:latin", NS)
                            ea_el = r_xml.find(".//a:ea", NS)
                            if lat_el is not None and lat_el.attrib.get("typeface"):
                                latin_fonts_used.add(lat_el.attrib["typeface"])
                            if ea_el is not None and ea_el.attrib.get("typeface"):
                                ea_fonts_used.add(ea_el.attrib["typeface"])
                            elif contains_cjk(r.text):
                                missing_ea_font_issues.append(f"Slide {idx} CJK run missing <a:ea> font binding")

                            # Verify WCAG 2.1 contrast of run fill against effective slide background!
                            srgb_r = r_xml.find(".//a:solidFill/a:srgbClr", NS)
                            sch_r = r_xml.find(".//a:solidFill/a:schemeClr", NS)
                            run_fg = None
                            if srgb_r is not None and srgb_r.attrib.get("val"):
                                run_fg = "#" + srgb_r.attrib["val"].upper()
                            elif sch_r is not None and sch_r.attrib.get("val"):
                                sk = l_cmap.get(sch_r.attrib["val"], sch_r.attrib["val"])
                                run_fg = clr_scheme.get(sk)
                            if run_fg:
                                cr_val = wcag_contrast_ratio(run_fg, eff_bg_hex)
                                min_cr = 3.0 if (max_run_pt >= 18.0 or (is_bold_r and max_run_pt >= 14.0)) else 4.5
                                if cr_val < min_cr:
                                    contrast_issues.append(f"Slide {idx} '{shp.name}' contrast {cr_val:.2f} < {min_cr} ({run_fg} on {eff_bg_hex})")
                        except Exception:
                            pass
                    eff_min_pt = min_run_pt if min_run_pt is not None else 16.0
                    if eff_min_pt < floor_pt - 0.05:
                        tiny_font_issues.append(f"Slide {idx} '{shp.name}' font {eff_min_pt:.1f}pt below floor {floor_pt}pt")
                    n_ln = estimate_wrapped_lines(ptxt, max(30.0, w_pt - int(para.level or 0) * 16.0), max_run_pt)
                    est_h_pt += n_ln * (max_run_pt * 1.22) + (4.5 if p_i > 0 else 0.0)

                if not is_bottom_strip and est_h_pt > h_pt * 1.10 + 6.0:
                    overflow_issues.append(f"Slide {idx} '{shp.name}' text height {est_h_pt:.1f}pt exceeds box {h_pt:.1f}pt")
                    flagged_slides_map.setdefault(idx, []).append("text_overflow")

        pptx_pics_per_slide.append(slide_pic_count)
        if idx > 1:
            if has_footer:
                footer_present_count += 1
            if has_pagenum:
                pagenum_present_count += 1

        # Pairwise collision check among slide shapes AND against sidebar/logo decorative obstacles
        for i_a in range(len(content_boxes)):
            na, ba = content_boxes[i_a]
            for i_b in range(i_a + 1, len(content_boxes)):
                nb, bb = content_boxes[i_b]
                ov = _boxes_overlap_ratio(ba, bb)
                if ov > 0.08:
                    collision_issues.append(f"Slide {idx} shapes '{na}' and '{nb}' overlap ({ov:.1%})")
                    flagged_slides_map.setdefault(idx, []).append("shape_overlap")
            for dna, dba in decorative_boxes:
                ov_d = _boxes_overlap_ratio(ba, dba)
                if ov_d > 0.10:
                    collision_issues.append(f"Slide {idx} shape '{na}' collides with decorative obstacle '{dna}' ({ov_d:.1%})")
                    flagged_slides_map.setdefault(idx, []).append("logo_overlap")

        joined_slide_txt = " ".join(slide_text_parts)

        # Verify PDF page text presence when rendered via LibreOffice
        if render_info.get("soffice_used") and idx <= len(pdf_page_texts):
            p_txt = pdf_page_texts[idx - 1]
            for anc in expected_pdf_anchors:
                anc_clean = " ".join(anc.split())
                if len(anc_clean) >= 3 and anc_clean not in p_txt:
                    pdf_missing_text_issues.append(f"Slide {idx} expected text '{anc_clean}' missing/clipped in exported PDF")
                    flagged_slides_map.setdefault(idx, []).append("pdf_missing_text")

        notes_txt = ""
        try:
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                notes_txt = slide.notes_slide.notes_text_frame.text.strip()
        except Exception:
            notes_txt = ""
        if not notes_txt:
            notes_issues.append(f"Slide {idx} missing speaker notes")
        else:
            b_blob = " ".join(bullet_text_parts)
            clean_narration = _strip_notes_wrappers(notes_txt)
            jac = _ngram_jaccard(clean_narration, b_blob)
            if b_blob and len(b_blob) >= 30 and jac >= 0.58:
                notes_issues.append(f"Slide {idx} speaker notes redundant with slide bullets (overlap={jac:.2f})")

        if idx <= len(plan_slides):
            ps = plan_slides[idx - 1]
            ev = ps.get("evidence", {})
            if not ev.get("locator") or not ev.get("source_file"):
                missing_evidence_slides.append(idx)

            # Check every planned figure's exact label AND every planned table's exact label on this slide!
            for pfig in ps.get("figures", []):
                flbl = pfig.get("label", "")
                if flbl and not re.search(re.escape(flbl) + r"(?![0-9A-Za-z])", joined_slide_txt, re.I):
                    citation_issues.append(f"Slide {idx} missing exact figure label/citation '{flbl}'")
            for ptbl in ps.get("tables", []):
                tlbl = ptbl.get("label", "")
                if tlbl and not re.search(re.escape(tlbl) + r"(?![0-9A-Za-z])", joined_slide_txt, re.I):
                    citation_issues.append(f"Slide {idx} missing exact table label/citation '{tlbl}'")

            if slide_pic_count > 0 and not ps.get("figures") and not FIG_REF_RE.search(joined_slide_txt):
                citation_issues.append(f"Slide {idx} embeds {slide_pic_count} picture(s) without figure citation")

            anchors_to_verify = list(dict.fromkeys(
                ev.get("immutable_source_quantitative_anchors", []) + ev.get("quantitative_anchors", [])
            ))
            for qtok in anchors_to_verify:
                if not contains_quant_token_exact(joined_slide_txt, qtok):
                    dropped_quant_tokens.append({"slide": idx, "missing_token": qtok})

            planned_figs_n = len(ps.get("figures", []))
            if slide_pic_count < planned_figs_n:
                omitted_planned_items.append({"slide": idx, "item": "figures", "planned": planned_figs_n, "rendered": slide_pic_count})
            planned_charts_n = len(ps.get("charts", []))
            if slide_chart_count != planned_charts_n:
                omitted_planned_items.append({"slide": idx, "item": "charts", "planned": planned_charts_n, "rendered": slide_chart_count})
            planned_groups_n = len(ps.get("diagram_groups", []))
            if planned_groups_n > 0 and slide_group_count == 0 and all(g.get("transplant_via_opc") for g in ps.get("diagram_groups", [])):
                # Note: authored fallback groups expand to autoshapes; transplanted groups stay GROUP
                if (adapt_manifest or {}).get("slides", [{}])[idx - 1].get("embedded_groups_count", 0) < planned_groups_n:
                    omitted_planned_items.append({"slide": idx, "item": "diagram_groups", "planned": planned_groups_n, "rendered": slide_group_count})
            planned_tbls = ps.get("tables", [])
            if len(slide_table_rows) != len(planned_tbls):
                omitted_planned_items.append({"slide": idx, "item": "tables", "planned": len(planned_tbls), "rendered": len(slide_table_rows)})
            else:
                for ti, ptbl in enumerate(planned_tbls):
                    p_rows = len(ptbl.get("rows", []))
                    if slide_table_rows[ti] != p_rows:
                        omitted_planned_items.append({"slide": idx, "item": f"table_{ti+1}_rows", "planned": p_rows, "rendered": slide_table_rows[ti]})
            for bi, pb in enumerate(ps.get("bullets", []), start=1):
                pb_txt = (pb.get("text", "") if isinstance(pb, dict) else str(pb)).strip()
                if pb_txt and pb_txt not in joined_slide_txt:
                    omitted_planned_items.append({"slide": idx, "item": f"bullet_{bi}", "text_preview": pb_txt[:48]})
        else:
            missing_evidence_slides.append(idx)

    # Evaluate title drift WITHIN equivalent layout partnames (never penalizing intentional multi-layout designs!)
    title_drift_pt = 0.0
    for _, pos_list in title_positions_by_layout.items():
        if len(pos_list) >= 2:
            ls = [p[0] for p in pos_list]
            ts = [p[1] for p in pos_list]
            drift = max((max(ls) - min(ls)) / EMU_PER_PT, (max(ts) - min(ts)) / EMU_PER_PT)
            title_drift_pt = max(title_drift_pt, drift)

    non_cover_count = max(0, n_slides - 1)

    # Check exact AND min/max slide count bounds!
    slide_count_violations: list[str] = []
    if plan_constraints.get("exact_slides") is not None and n_slides != int(plan_constraints["exact_slides"]):
        slide_count_violations.append(f"slide_count {n_slides} != exact_slides {plan_constraints['exact_slides']}")
    if plan_constraints.get("min_slides") is not None and n_slides < int(plan_constraints["min_slides"]):
        slide_count_violations.append(f"slide_count {n_slides} < min_slides {plan_constraints['min_slides']}")
    if plan_constraints.get("max_slides") is not None and n_slides > int(plan_constraints["max_slides"]):
        slide_count_violations.append(f"slide_count {n_slides} > max_slides {plan_constraints['max_slides']}")

    obj_accounting = (slide_plan or {}).get("source_object_accounting", {"passed": True})
    manifest_fit_failures = (adapt_manifest or {}).get("fit_failures", [])

    # Generate numbered contact sheet & high-res crops for flagged slides
    png_list = [Path(p) for p in render_info.get("preview_pngs", [])]
    contact_sheet_path = None
    flagged_crop_paths: list[str] = []
    if png_list:
        preview_root = png_list[0].parent
        contact_sheet_path = build_numbered_contact_sheet(
            [str(p) for p in png_list],
            preview_root / "contact_sheet.png",
            flagged_slides=flagged_slides_map,
        )
        if flagged_slides_map:
            crops_dir = preview_root / "flagged_crops"
            crops_dir.mkdir(parents=True, exist_ok=True)
            for fs_no, reasons in sorted(flagged_slides_map.items()):
                if 1 <= fs_no <= len(png_list) and png_list[fs_no - 1].is_file():
                    tag = "_".join(sorted(set(reasons)))[:32]
                    dst_crop = crops_dir / f"slide_{fs_no:02d}_{tag}.png"
                    shutil.copy2(png_list[fs_no - 1], dst_crop)
                    flagged_crop_paths.append(str(dst_crop.resolve()))

    pdf_p = Path(render_info.get("rendered_pdf", ""))
    pdf_pages = int(render_info.get("pdf_page_count", 0))
    blank_pngs: list[str] = []
    ar_mismatch_pngs: list[str] = []
    expected_ar = sw / max(1, sh)
    for pp in png_list:
        if not pp.is_file():
            blank_pngs.append(str(pp))
            continue
        with Image.open(pp) as pim:
            pw_i, ph_i = pim.size
            if abs((pw_i / max(1, ph_i)) - expected_ar) / expected_ar > 0.03:
                ar_mismatch_pngs.append(pp.name)
            if max(ImageStat.Stat(pim.convert("L")).stddev) < 1.5:
                blank_pngs.append(pp.name)

    pdf_clipped_spans = render_info.get("pdf_clipped_text_spans", [])
    used_masters_count = max(1, len(prs.slide_masters))

    gates = {
        "gate1_master_and_layout_inheritance": {
            "passed": (
                n_slides > 0
                and sw == tpl_sw
                and sh == tpl_sh
                and out_masters_valid
                and master_linked_slides == n_slides
                and len(demo_leak_issues) == 0
            ),
            "master_linked_slides": f"{master_linked_slides}/{n_slides}",
            "inherited_placeholder_slides": f"{inherited_ph_slides}/{n_slides}",
            "canvas_size_matches_template": (sw == tpl_sw and sh == tpl_sh),
            "target_template_theme_fingerprints_matched": out_masters_valid,
            "demo_leak_issues": demo_leak_issues,
        },
        "gate2_canvas_bounds_and_zero_collision": {
            "passed": len(out_of_bounds_issues) == 0 and len(collision_issues) == 0,
            "out_of_bounds_count": len(out_of_bounds_issues),
            "collision_count": len(collision_issues),
            "issues": (out_of_bounds_issues + collision_issues)[:12],
        },
        "gate3_typography_ladder_and_zero_overflow": {
            "passed": (
                len(tiny_font_issues) == 0
                and len(overflow_issues) == 0
                and len(manifest_fit_failures) == 0
                and len(contrast_issues) == 0
                and len(missing_ea_font_issues) == 0
            ),
            "tiny_font_violations": len(tiny_font_issues),
            "overflow_violations": len(overflow_issues),
            "adapter_fit_failures": manifest_fit_failures,
            "contrast_violations": len(contrast_issues),
            "missing_cjk_ea_bindings": len(missing_ea_font_issues),
            "issues": (tiny_font_issues + overflow_issues + contrast_issues + missing_ea_font_issues)[:12],
        },
        "gate4_figure_aspect_ratio_and_citations": {
            "passed": len(aspect_ratio_issues) == 0 and len(citation_issues) == 0,
            "total_pictures_checked": total_pictures,
            "max_aspect_ratio_delta": round(max_ar_delta, 6),
            "issues": (aspect_ratio_issues + citation_issues)[:12],
        },
        "gate5_full_deck_batch_consistency": {
            "passed": (
                title_drift_pt <= 4.0
                and footer_present_count == non_cover_count
                and pagenum_present_count == non_cover_count
                and len(latin_fonts_used) <= 2 * used_masters_count
                and len(ea_fonts_used) <= 2 * used_masters_count
            ),
            "within_layout_title_max_drift_pt": round(title_drift_pt, 2),
            "content_title_max_drift_pt": round(title_drift_pt, 2),
            "footer_coverage_non_cover": f"{footer_present_count}/{non_cover_count}",
            "slide_number_coverage_non_cover": f"{pagenum_present_count}/{non_cover_count}",
            "latin_fonts_used": sorted(latin_fonts_used),
            "ea_fonts_used": sorted(ea_fonts_used),
        },
        "gate6_scientific_evidence_and_notes_fidelity": {
            "passed": (
                len(missing_evidence_slides) == 0
                and len(dropped_quant_tokens) == 0
                and len(omitted_planned_items) == 0
                and len(notes_issues) == 0
                and len(slide_count_violations) == 0
                and bool(obj_accounting.get("passed", True))
            ),
            "missing_evidence_slides": missing_evidence_slides,
            "dropped_quantitative_tokens": dropped_quant_tokens,
            "omitted_planned_items": omitted_planned_items,
            "source_object_accounting": obj_accounting,
            "slide_count_violations": slide_count_violations,
            "speaker_notes_issues": notes_issues[:10],
        },
        "gate7_export_render_parity": {
            "passed": (
                pdf_p.is_file()
                and pdf_pages == n_slides
                and len(png_list) == n_slides
                and len(blank_pngs) == 0
                and len(ar_mismatch_pngs) == 0
                and len(pdf_missing_text_issues) == 0
                and len(pdf_clipped_spans) == 0
                and len(render_info.get("tofu_replacement_pages", [])) == 0
            ),
            "renderer_backend": render_info.get("renderer_backend"),
            "soffice_used": bool(render_info.get("soffice_used")),
            "real_office_render_verified": bool(render_info.get("soffice_used")),
            "diagnostic_preview_only": bool(render_info.get("diagnostic_preview_only", not render_info.get("soffice_used"))),
            "pdf_pages_match_pptx": f"{pdf_pages}/{n_slides}",
            "png_previews_valid": f"{len(png_list) - len(blank_pngs)}/{n_slides}",
            "contact_sheet_png": contact_sheet_path,
            "flagged_crops": flagged_crop_paths,
            "pdf_missing_text_issues": pdf_missing_text_issues[:10],
            "pdf_clipped_text_spans": pdf_clipped_spans[:10],
            "tofu_pages": render_info.get("tofu_replacement_pages", []),
        },
    }

    passed_count = sum(1 for g in gates.values() if g["passed"])
    return {
        "overall_passed": passed_count == len(gates),
        "gates_passed": passed_count,
        "gates_total": len(gates),
        "slide_count": n_slides,
        "contact_sheet_png": contact_sheet_path,
        "flagged_crops": flagged_crop_paths,
        "gates": gates,
    }
