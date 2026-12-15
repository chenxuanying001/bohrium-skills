#!/usr/bin/env python3
"""Staged PDF & Per-Slide PNG Preview Renderer with Tool Probing & Budgeted Fallbacks (v4.0).

Key v4.0 upgrades (closing Codex v3 P1.1 findings):
1. Quoted Argv Tool Parsing & Working-Executable Probing (`resolve_render_binaries`):
   - Preserves quoted executable paths and extra arguments from `resources.yaml` via `shlex.split`.
   - Actively probes declared `office-renderer` and `pdf-render-tool` commands before selecting them,
     falling back to working system `soffice`/`libreoffice` or `pdftoppm`/`PyMuPDF` when a declared tool is broken
     while recording `declared_tool_probe_warnings` honestly.
2. Strictly Separated Native PDF vs PNG Rasterization Stages + Remaining-Time Budget:
   - Stage 1 converts `.pptx -> native .pdf` within remaining wall-clock budget.
   - Stage 2 rasterizes `.pdf -> slide_01..NN.png`: if `pdftoppm` fails or times out AFTER valid native PDF creation,
     falls back to `PyMuPDF` on the **exact same valid native PDF** — NEVER overwriting a valid native PDF with
     a diagnostic geometry PDF!
   - When Stage 1 itself falls back to geometry preview, writes `diagnostic_preview.pdf` explicitly alongside
     `output_pdf` (when absent) with `is_diagnostic_fallback_pdf=True`.
3. Stale Preview Purge, Content-Region Blank Detection & Font Substitution Mapping:
   - Purges stale `slide_*.png` and `contact_sheet.png` before rendering so shorter retries leave zero orphan PNGs.
   - Reconciles hidden slides (`show="0"`), checks shape-interior content pixel variance (distinguishing sparse covers
     from blank template-decorated pages), extracts per-page PDF text spans, and maps requested PPTX fonts vs rendered PDF fonts.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import shlex
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np  # type: ignore
from PIL import Image, ImageDraw, ImageFont  # type: ignore
from pptx import Presentation  # type: ignore
from pptx.enum.shapes import MSO_SHAPE_TYPE  # type: ignore

from contract_guard import load_resources_manifest
from source_ingestor import _iter_shapes_with_transforms

EMU_PER_PT = 12700
NO_LINE_START = set("），。、：；！？%）],.:;!?%")


def emu_to_pt(val: int | float) -> float:
    return float(val) / EMU_PER_PT


def _probe_executable_argv(argv: list[str], probe_flag: str = "--version", timeout_sec: float = 5.0) -> tuple[bool, str]:
    if not argv or not argv[0]:
        return False, "empty command"
    exe = argv[0]
    exe_path = Path(exe)
    resolved = str(exe_path) if exe_path.is_file() else shutil.which(exe)
    if not resolved:
        return False, f"executable not found: {exe}"
    try:
        proc = subprocess.run(
            [resolved] + argv[1:] + [probe_flag],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        # pdftoppm -v writes version to stderr and exits 0 or 99; broken scripts exit 127/1 without version banner
        if proc.returncode == 0 or ("pdftoppm" in Path(resolved).name.lower() and "version" in combined.lower()):
            return True, resolved
        return False, f"probe {resolved} {probe_flag} exited with {proc.returncode}: {combined[:160]}"
    except Exception as exc:
        return False, f"probe {resolved} failed: {exc}"


def resolve_render_binaries(search_roots: list[Path] | None = None) -> dict[str, Any]:
    """Resolve and probe working `office-renderer` and `pdf-render-tool` commands (preserving quoted argvs)."""
    res = load_resources_manifest(search_roots)
    declared_cmds = res.get("declared_tool_commands", {})
    declared_strs = res.get("declared_tools", {})
    probe_warnings: list[str] = []

    office_candidates: list[tuple[str, list[str]]] = []
    if "office-renderer" in declared_cmds:
        office_candidates.append(("resources.yaml(office-renderer)", list(declared_cmds["office-renderer"])))
    elif "office-renderer" in declared_strs:
        office_candidates.append(("resources.yaml(office-renderer)", shlex.split(str(declared_strs["office-renderer"]), posix=(os.name != "nt"))))

    for cmd in ("soffice", "libreoffice"):
        found = shutil.which(cmd)
        if found:
            office_candidates.append((f"PATH({cmd})", [found]))
    for c in (
        Path("/usr/bin/soffice"),
        Path("/usr/bin/libreoffice"),
        Path("C:/Program Files/LibreOffice/program/soffice.exe"),
        Path("C:/Program Files (x86)/LibreOffice/program/soffice.exe"),
    ):
        if c.is_file():
            office_candidates.append((f"system({c})", [str(c)]))

    chosen_office_argv: list[str] | None = None
    chosen_office_source: str | None = None
    seen_office: set[tuple[str, ...]] = set()
    for src_label, cand_argv in office_candidates:
        key = tuple(cand_argv)
        if not key or key in seen_office:
            continue
        seen_office.add(key)
        ok, info = _probe_executable_argv(cand_argv, "--version", timeout_sec=6.0)
        if ok:
            chosen_office_argv = [info] + cand_argv[1:]
            chosen_office_source = src_label
            break
        if src_label.startswith("resources.yaml"):
            probe_warnings.append(f"Declared office-renderer unusable ({info}); probing fallback executables.")

    pdf_candidates: list[tuple[str, list[str]]] = []
    if "pdf-render-tool" in declared_cmds:
        pdf_candidates.append(("resources.yaml(pdf-render-tool)", list(declared_cmds["pdf-render-tool"])))
    elif "pdf-render-tool" in declared_strs:
        pdf_candidates.append(("resources.yaml(pdf-render-tool)", shlex.split(str(declared_strs["pdf-render-tool"]), posix=(os.name != "nt"))))
    found_ppm = shutil.which("pdftoppm")
    if found_ppm:
        pdf_candidates.append(("PATH(pdftoppm)", [found_ppm]))

    chosen_pdf_argv: list[str] | None = None
    chosen_pdf_source: str | None = None
    seen_pdf: set[tuple[str, ...]] = set()
    for src_label, cand_argv in pdf_candidates:
        key = tuple(cand_argv)
        if not key or key in seen_pdf:
            continue
        seen_pdf.add(key)
        flag = "-v" if "pdftoppm" in Path(cand_argv[0]).name.lower() else "--version"
        ok, info = _probe_executable_argv(cand_argv, flag, timeout_sec=5.0)
        if ok:
            chosen_pdf_argv = [info] + cand_argv[1:]
            chosen_pdf_source = src_label
            break
        if src_label.startswith("resources.yaml"):
            probe_warnings.append(f"Declared pdf-render-tool unusable ({info}); falling back to working rasterizer.")

    return {
        "office_renderer": chosen_office_argv[0] if chosen_office_argv else None,
        "office_renderer_argv": chosen_office_argv,
        "office_renderer_source": chosen_office_source,
        "pdf_render_tool": chosen_pdf_argv[0] if chosen_pdf_argv else None,
        "pdf_render_tool_argv": chosen_pdf_argv,
        "pdf_render_tool_source": chosen_pdf_source,
        "probe_warnings": probe_warnings,
    }


def discover_ttf_font(prefer_bold: bool = False) -> Path | None:
    win_fonts = Path("C:/Windows/Fonts")
    candidates = []
    if prefer_bold:
        candidates.extend([
            win_fonts / "msyhbd.ttc",
            win_fonts / "simhei.ttf",
            Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
            Path("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
            win_fonts / "arialbd.ttf",
        ])
    candidates.extend([
        win_fonts / "msyh.ttc",
        win_fonts / "simhei.ttf",
        win_fonts / "simsun.ttc",
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
        Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/System/Library/Fonts/PingFang.ttc"),
        win_fonts / "calibri.ttf",
        win_fonts / "arial.ttf",
    ])
    for p in candidates:
        if p.is_file():
            return p

    linux_font_root = Path("/usr/share/fonts")
    if linux_font_root.is_dir():
        for ext in ("*.ttc", "*.ttf", "*.otf"):
            matches = sorted(linux_font_root.rglob(ext))
            for m in matches:
                if any(k in m.name.lower() for k in ("noto", "cjk", "wqy", "han", "droid", "dejavu")):
                    return m
            if matches:
                return matches[0]
    return None


def _load_pil_font(font_path: Path | None, px_size: int) -> Any:
    if font_path is not None:
        try:
            return ImageFont.truetype(str(font_path), max(10, px_size))
        except Exception:
            pass
    return ImageFont.load_default()


def _wrap_text_pil(draw: Any, text: str, font: Any, max_width_px: int) -> list[str]:
    lines: list[str] = []
    for raw_line in text.splitlines() or [""]:
        if not raw_line.strip():
            lines.append("")
            continue
        cur = ""
        for ch in raw_line:
            trial = cur + ch
            w = draw.textlength(trial, font=font)
            if w <= max_width_px or not cur or (ch in NO_LINE_START and w <= max_width_px * 1.07):
                cur = trial
            else:
                if ch != " " and " " in cur and ord(ch) < 128:
                    last_sp = cur.rfind(" ")
                    if last_sp > len(cur) * 0.55:
                        lines.append(cur[:last_sp])
                        cur = cur[last_sp + 1 :] + ch
                        continue
                if ch in NO_LINE_START and len(cur) >= 2:
                    lines.append(cur[:-1])
                    cur = cur[-1] + ch
                else:
                    lines.append(cur)
                    cur = ch.lstrip()
        if cur:
            lines.append(cur)
    return lines


def _extract_slide_bg_rgb(slide: Any) -> tuple[int, int, int]:
    for obj in (slide, slide.slide_layout, slide.slide_layout.slide_master if slide.slide_layout else None):
        if obj is None:
            continue
        try:
            fill = obj.background.fill
            if fill and fill.fore_color and fill.fore_color.rgb is not None:
                c = fill.fore_color.rgb
                return (c[0], c[1], c[2])
        except Exception:
            pass
    return (255, 255, 255)


def _purge_stale_previews(previews_dir: Path) -> int:
    if not previews_dir.is_dir():
        return 0
    removed = 0
    for old_f in list(previews_dir.glob("slide_*.png")):
        try:
            old_f.unlink()
            removed += 1
        except OSError:
            pass
    cs = previews_dir / "contact_sheet.png"
    if cs.is_file():
        try:
            cs.unlink()
        except OSError:
            pass
    return removed


def _extract_deck_render_expectations(pptx_path: Path) -> dict[str, Any]:
    """Collect expected visible slides, hidden slides, requested fonts, and content bounding boxes."""
    prs = Presentation(str(pptx_path))
    w_pt = emu_to_pt(prs.slide_width)
    h_pt = emu_to_pt(prs.slide_height)
    requested_fonts: set[str] = set()

    # Check theme fonts
    from lxml import etree  # type: ignore

    for master in prs.slide_masters:
        for rel in master.part.rels.values():
            if "theme" in rel.reltype:
                try:
                    root = etree.fromstring(rel.target_part.blob)
                    for tf in root.xpath(".//*[local-name()='latin' or local-name()='ea']/@typeface"):
                        if tf and not str(tf).startswith("+"):
                            requested_fonts.add(str(tf))
                except Exception:
                    pass

    visible_slides: list[dict[str, Any]] = []
    hidden_slides: list[int] = []
    all_slides: list[dict[str, Any]] = []

    for s_idx, slide in enumerate(prs.slides, start=1):
        is_hidden = slide._element.get("show") in {"0", "false"}
        if is_hidden:
            hidden_slides.append(s_idx)
        title_txt = slide.shapes.title.text.strip() if slide.shapes.title is not None else ""
        content_boxes_norm: list[list[float]] = []
        has_visual = False

        for shp, _, cbox in _iter_shapes_with_transforms(slide.shapes):
            if shp.shape_type == MSO_SHAPE_TYPE.GROUP:
                continue
            bx, by, bw, bh = cbox
            if bw <= 2.0 or bh <= 2.0:
                continue
            has_content = False
            if shp.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(shp, "image") or getattr(shp, "has_chart", False) or shp.has_table:
                has_content = True
                has_visual = True
            elif shp.has_text_frame and shp.text_frame.text.strip():
                has_content = True
                if not title_txt and by < h_pt * 0.22:
                    title_txt = shp.text_frame.text.strip().splitlines()[0]
                for p in shp.text_frame.paragraphs:
                    for r in p.runs:
                        if r.font.name:
                            requested_fonts.add(str(r.font.name))
            if has_content and by < h_pt * 0.90:
                content_boxes_norm.append([
                    max(0.0, min(1.0, bx / max(1.0, w_pt))),
                    max(0.0, min(1.0, by / max(1.0, h_pt))),
                    max(0.01, min(1.0, (bx + bw) / max(1.0, w_pt))),
                    max(0.01, min(1.0, (by + bh) / max(1.0, h_pt))),
                ])

        rec = {
            "slide_number": s_idx,
            "is_hidden": is_hidden,
            "expected_title": title_txt,
            "has_visual": has_visual,
            "content_boxes_norm": content_boxes_norm,
        }
        all_slides.append(rec)
        if not is_hidden:
            visible_slides.append(rec)

    return {
        "total_slides": len(all_slides),
        "visible_slides": visible_slides,
        "all_slides": all_slides,
        "hidden_slide_numbers": hidden_slides,
        "requested_fonts": sorted(requested_fonts),
    }


def _render_pptx_via_geometry_fallback(
    pptx_path: Path,
    output_pdf: Path,
    diagnostic_pdf: Path,
    previews_dir: Path,
    dpi: int = 150,
    preserve_existing_valid_pdf: bool = False,
) -> dict[str, Any]:
    """Transform-aware diagnostic geometry preview renderer (writes `diagnostic_preview.pdf` under distinct identity)."""
    try:
        import pymupdf as fitz  # type: ignore
    except ImportError:
        import fitz  # type: ignore

    prs = Presentation(str(pptx_path))
    w_pt = emu_to_pt(prs.slide_width)
    h_pt = emu_to_pt(prs.slide_height)
    scale = dpi / 72.0
    canvas_w = int(round(w_pt * scale))
    canvas_h = int(round(h_pt * scale))

    reg_font_path = discover_ttf_font(prefer_bold=False)
    bold_font_path = discover_ttf_font(prefer_bold=True) or reg_font_path

    previews_dir.mkdir(parents=True, exist_ok=True)
    _purge_stale_previews(previews_dir)
    pdf_doc = fitz.open()
    png_paths: list[str] = []

    for s_idx, slide in enumerate(prs.slides, start=1):
        bg_rgb = _extract_slide_bg_rgb(slide)
        im = Image.new("RGB", (canvas_w, canvas_h), bg_rgb)
        draw = ImageDraw.Draw(im)
        title_id = slide.shapes.title.shape_id if slide.shapes.title is not None else -1

        for shp, _, cbox in _iter_shapes_with_transforms(slide.shapes):
            if shp.shape_type == MSO_SHAPE_TYPE.GROUP:
                continue
            x0 = int(round(cbox[0] * scale))
            y0 = int(round(cbox[1] * scale))
            sw = max(4, int(round(cbox[2] * scale)))
            sh = max(4, int(round(cbox[3] * scale)))

            if shp.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(shp, "image"):
                try:
                    with Image.open(io.BytesIO(shp.image.blob)) as pic_im:
                        cl = float(getattr(shp, "crop_left", 0.0) or 0.0)
                        ct = float(getattr(shp, "crop_top", 0.0) or 0.0)
                        cr = float(getattr(shp, "crop_right", 0.0) or 0.0)
                        cb = float(getattr(shp, "crop_bottom", 0.0) or 0.0)
                        pw, ph = pic_im.size
                        if any(v > 0.001 for v in (cl, ct, cr, cb)):
                            pic_im = pic_im.crop((
                                int(pw * cl),
                                int(ph * ct),
                                max(int(pw * cl) + 1, int(pw * (1.0 - cr))),
                                max(int(ph * ct) + 1, int(ph * (1.0 - cb))),
                            ))
                        pic_rgba = pic_im.convert("RGBA").resize((sw, sh), Image.Resampling.LANCZOS)
                        rot = float(getattr(shp, "rotation", 0.0) or 0.0)
                        if abs(rot) > 0.5:
                            pic_rgba = pic_rgba.rotate(-rot, expand=True, resample=Image.Resampling.BICUBIC)
                            rx = x0 + (sw - pic_rgba.width) // 2
                            ry = y0 + (sh - pic_rgba.height) // 2
                            im.paste(pic_rgba, (rx, ry), pic_rgba)
                        else:
                            im.paste(pic_rgba, (x0, y0), pic_rgba)
                except Exception:
                    draw.rectangle([x0, y0, x0 + sw, y0 + sh], outline=(180, 180, 180), width=2)
                continue

            if getattr(shp, "has_chart", False):
                draw.rectangle([x0, y0, x0 + sw, y0 + sh], fill=(248, 250, 252), outline=(100, 116, 139), width=2)
                cf = _load_pil_font(bold_font_path, int(round(12 * scale)))
                try:
                    c_lbl = f"[Native Chart: {shp.chart.chart_type}]"
                except Exception:
                    c_lbl = "[Native Chart]"
                draw.text((x0 + 12, y0 + sh // 2 - 10), c_lbl, fill=(15, 41, 66), font=cf)
                continue

            if shp.has_table:
                tbl = shp.table
                n_rows = len(tbl.rows)
                n_cols = len(tbl.columns)
                col_widths = [max(10, int(round(emu_to_pt(c.width) * scale))) for c in tbl.columns]
                if sum(col_widths) <= 0:
                    col_widths = [sw // max(1, n_cols)] * n_cols
                row_heights = [max(16, int(round(emu_to_pt(r.height) * scale))) for r in tbl.rows]
                if sum(row_heights) <= 0:
                    row_heights = [max(22, sh // max(1, n_rows))] * n_rows
                cy = y0
                cell_font = _load_pil_font(reg_font_path, int(round(12.0 * scale)))
                cell_font_sm = _load_pil_font(reg_font_path, int(round(10.0 * scale)))
                hdr_font = _load_pil_font(bold_font_path, int(round(12.0 * scale)))
                for r_i, row in enumerate(tbl.rows):
                    rh = row_heights[r_i] if r_i < len(row_heights) else (sh // max(1, n_rows))
                    cx = x0
                    for c_i, cell in enumerate(row.cells):
                        cw = col_widths[c_i] if c_i < len(col_widths) else (sw // max(1, n_cols))
                        if getattr(cell, "is_spanned", False):
                            cx += cw
                            continue
                        sw_cells = max(1, int(getattr(cell, "span_width", 1) or 1))
                        sh_cells = max(1, int(getattr(cell, "span_height", 1) or 1))
                        span_w = sum(col_widths[c_i : min(len(col_widths), c_i + sw_cells)])
                        span_h = sum(row_heights[r_i : min(len(row_heights), r_i + sh_cells)])
                        bg = (15, 41, 66) if r_i == 0 else ((248, 250, 252) if r_i % 2 == 1 else (255, 255, 255))
                        fg = (255, 255, 255) if r_i == 0 else (15, 23, 42)
                        draw.rectangle([cx, cy, cx + span_w, cy + span_h], fill=bg, outline=(203, 213, 225), width=1)
                        txt = cell.text.strip()
                        f_use = hdr_font if r_i == 0 else cell_font
                        wrapped = _wrap_text_pil(draw, txt, f_use, max(16, span_w - 10))
                        line_px = int(13.5 * scale)
                        if len(wrapped) > 1 and r_i > 0:
                            f_use = cell_font_sm
                            wrapped = _wrap_text_pil(draw, txt, f_use, max(16, span_w - 10))
                            line_px = int(11.0 * scale)
                        max_vis_lines = max(1, span_h // max(1, line_px))
                        vis_lines = wrapped[:max_vis_lines]
                        ty = cy + max(2, (span_h - len(vis_lines) * line_px) // 2)
                        for ln in vis_lines:
                            draw.text((cx + 6, ty), ln, fill=fg, font=f_use)
                            ty += line_px
                        cx += cw
                    cy += rh
                continue

            if shp.has_text_frame:
                paras = shp.text_frame.paragraphs
                if not any(p.text.strip() for p in paras):
                    continue
                is_title = shp.shape_id == title_id
                pad_x = int(round(6 * scale))
                cur_y = y0 + int(round(4 * scale))
                max_w = max(24, sw - 2 * pad_x)

                for p in paras:
                    raw_t = p.text.strip()
                    if not raw_t:
                        continue
                    f_pt = 24.0 if is_title else 16.0
                    is_bold = is_title
                    rgb = (15, 41, 66) if is_title else (30, 41, 59)
                    if p.runs:
                        r0 = p.runs[0]
                        if r0.font.size is not None:
                            f_pt = emu_to_pt(r0.font.size)
                        if r0.font.bold:
                            is_bold = True
                        try:
                            if r0.font.color and r0.font.color.rgb is not None:
                                c_rgb = r0.font.color.rgb
                                rgb = (c_rgb[0], c_rgb[1], c_rgb[2])
                        except Exception:
                            pass

                    lvl = int(getattr(p, "level", 0) or 0)
                    indent_px = int(round(lvl * 16 * scale))
                    disp_t = raw_t
                    if not is_title and shp.is_placeholder and cbox[1] < h_pt * 0.88:
                        ptype = str(shp.placeholder_format.type)
                        if not any(k in ptype for k in ("SUBTITLE", "FOOTER", "SLIDE_NUMBER", "CENTER_TITLE")) and s_idx > 1:
                            if not disp_t.startswith(("•", "-", "▪")):
                                disp_t = ("◦ " if lvl > 0 else "• ") + disp_t

                    px_sz = max(11, int(round(f_pt * scale)))
                    pil_f = _load_pil_font(bold_font_path if is_bold else reg_font_path, px_sz)
                    wrapped_lines = _wrap_text_pil(draw, disp_t, pil_f, max(20, max_w - indent_px))
                    line_step = int(round(px_sz * (1.24 if is_title else 1.34)))
                    for w_ln in wrapped_lines:
                        if cur_y + px_sz > canvas_h:
                            break
                        draw.text((x0 + pad_x + indent_px, cur_y), w_ln, fill=rgb, font=pil_f)
                        cur_y += line_step
                    cur_y += int(round(5 * scale))

        out_png = previews_dir / f"slide_{s_idx:02d}.png"
        im.save(out_png, format="PNG")
        png_paths.append(str(out_png.resolve()))

        png_bytes = out_png.read_bytes()
        pdf_page = pdf_doc.new_page(width=w_pt, height=h_pt)
        pdf_page.insert_image(fitz.Rect(0, 0, w_pt, h_pt), stream=png_bytes)

    diagnostic_pdf.parent.mkdir(parents=True, exist_ok=True)
    pdf_doc.save(str(diagnostic_pdf))
    pdf_doc.close()

    if not preserve_existing_valid_pdf:
        output_pdf.parent.mkdir(parents=True, exist_ok=True)
        if diagnostic_pdf.resolve() != output_pdf.resolve():
            shutil.copy2(diagnostic_pdf, output_pdf)

    return {
        "renderer_tier": "pymupdf_pillow_geometry_fallback",
        "pdf_rasterizer": "pillow_emu_geometry",
        "is_diagnostic_fallback_pdf": not preserve_existing_valid_pdf,
        "diagnostic_pdf_path": str(diagnostic_pdf.resolve()),
        "font_used": str(reg_font_path) if reg_font_path else "pillow_default",
        "pdf_path": str(output_pdf.resolve()),
        "png_paths": png_paths,
        "page_count": len(png_paths),
        "pdf_page_texts": [],
    }


def _convert_pptx_to_native_pdf(
    office_argv: list[str],
    pptx_path: Path,
    output_pdf: Path,
    timeout_sec: float,
) -> Path:
    """Stage 1 ONLY: Convert `.pptx` -> native `.pdf` and verify PDF readability before touching PNGs."""
    try:
        import pymupdf as fitz  # type: ignore
    except ImportError:
        import fitz  # type: ignore

    with tempfile.TemporaryDirectory(prefix="lo_profile_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        profile_uri = (tmp_path / "user_profile").as_uri()
        cmd = list(office_argv) + [
            "--headless",
            "--norestore",
            "--nolockcheck",
            f"-env:UserInstallation={profile_uri}",
            "--convert-to",
            "pdf",
            "--outdir",
            str(tmp_path),
            str(pptx_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=max(5.0, timeout_sec), check=False)
        produced_pdf = tmp_path / f"{pptx_path.stem}.pdf"
        if proc.returncode != 0 or not produced_pdf.is_file():
            raise RuntimeError(f"office-renderer ({office_argv[0]}) exited with {proc.returncode}: {(proc.stderr or proc.stdout)[:400]}")

        with fitz.open(str(produced_pdf)) as check_doc:
            if len(check_doc) < 1:
                raise RuntimeError("office-renderer produced an empty 0-page PDF.")

        output_pdf.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(produced_pdf, output_pdf)
    return output_pdf


def _rasterize_valid_native_pdf(
    valid_pdf_path: Path,
    pdf_render_argv: list[str] | None,
    previews_dir: Path,
    dpi: int,
    remaining_budget_sec: float,
) -> dict[str, Any]:
    """Stage 2 ONLY: Rasterize an already verified native PDF (falling back from `pdftoppm` to `PyMuPDF` WITHOUT replacing the PDF!)."""
    try:
        import pymupdf as fitz  # type: ignore
    except ImportError:
        import fitz  # type: ignore

    previews_dir.mkdir(parents=True, exist_ok=True)
    _purge_stale_previews(previews_dir)

    doc = fitz.open(str(valid_pdf_path))
    listed_fonts: set[str] = set()
    embedded_fonts: set[str] = set()
    pdf_page_texts: list[str] = []
    pdf_page_dims_pt: list[list[float]] = []

    for idx in range(len(doc)):
        page = doc[idx]
        pdf_page_dims_pt.append([round(float(page.rect.width), 2), round(float(page.rect.height), 2)])
        pdf_page_texts.append(page.get_text("text") or "")
        for f_info in page.get_fonts():
            f_ext = str(f_info[1]) if len(f_info) > 1 else "n/a"
            f_name = str(f_info[3]) if len(f_info) > 3 and f_info[3] else ""
            if f_name:
                clean_fn = f_name.split("+", 1)[-1]
                listed_fonts.add(clean_fn)
                if f_ext.lower() not in {"n/a", "", "none"}:
                    embedded_fonts.add(clean_fn)

    png_paths: list[str] = []
    rasterizer_used = "pymupdf"
    rasterizer_fallback_reason: str | None = None

    if pdf_render_argv and "pdftoppm" in Path(pdf_render_argv[0]).name.lower():
        try:
            with tempfile.TemporaryDirectory(prefix="pdftoppm_") as ppm_dir:
                prefix = Path(ppm_dir) / "page"
                r_proc = subprocess.run(
                    list(pdf_render_argv) + ["-png", "-r", str(dpi), str(valid_pdf_path), str(prefix)],
                    capture_output=True,
                    text=True,
                    timeout=max(5.0, min(45.0, remaining_budget_sec)),
                    check=False,
                )
                gen_files = sorted(Path(ppm_dir).glob("page-*.png"))
                if r_proc.returncode == 0 and len(gen_files) == len(doc):
                    for idx, gf in enumerate(gen_files, start=1):
                        # Physically verify each generated PNG before accepting pdftoppm output
                        with Image.open(gf) as check_im:
                            check_im.load()
                        out_png = previews_dir / f"slide_{idx:02d}.png"
                        shutil.copy2(gf, out_png)
                        png_paths.append(str(out_png.resolve()))
                    rasterizer_used = f"pdftoppm ({pdf_render_argv[0]})"
                else:
                    rasterizer_fallback_reason = (
                        f"pdftoppm exited with {r_proc.returncode} (produced {len(gen_files)}/{len(doc)} pages); rasterized valid native PDF via PyMuPDF."
                    )
        except Exception as exc:
            rasterizer_fallback_reason = f"pdftoppm failed ({exc}); rasterized valid native PDF via PyMuPDF."
            png_paths = []

    if not png_paths:
        _purge_stale_previews(previews_dir)
        for idx in range(len(doc)):
            pix = doc[idx].get_pixmap(dpi=dpi, alpha=False)
            out_png = previews_dir / f"slide_{idx + 1:02d}.png"
            pix.save(str(out_png))
            png_paths.append(str(out_png.resolve()))
        rasterizer_used = "pymupdf"

    doc.close()
    return {
        "pdf_rasterizer": rasterizer_used,
        "rasterizer_fallback_reason": rasterizer_fallback_reason,
        "listed_pdf_fonts": sorted(listed_fonts),
        "embedded_pdf_fonts": sorted(embedded_fonts),
        "pdf_page_texts": pdf_page_texts,
        "pdf_page_dims_pt": pdf_page_dims_pt,
        "png_paths": png_paths,
        "page_count": len(png_paths),
    }


def build_contact_sheet(png_paths: list[str], output_sheet: Path, cols: int = 3) -> str | None:
    if not png_paths:
        return None
    thumbs: list[Image.Image] = []
    thumb_w = 480
    for p in png_paths:
        with Image.open(p) as im:
            im.load()
            ar = im.height / max(im.width, 1)
            thumb_h = int(round(thumb_w * ar))
            thumbs.append(im.convert("RGB").resize((thumb_w, thumb_h), Image.Resampling.LANCZOS))

    th_h = thumbs[0].height
    n_cols = min(cols, len(thumbs))
    n_rows = int(math.ceil(len(thumbs) / n_cols))
    pad = 16
    sheet_w = n_cols * thumb_w + (n_cols + 1) * pad
    sheet_h = n_rows * th_h + (n_rows + 1) * pad

    sheet = Image.new("RGB", (sheet_w, sheet_h), (241, 245, 249))
    draw = ImageDraw.Draw(sheet)
    for idx, th in enumerate(thumbs):
        r = idx // n_cols
        c = idx % n_cols
        x = pad + c * (thumb_w + pad)
        y = pad + r * (th_h + pad)
        sheet.paste(th, (x, y))
        draw.rectangle([x - 1, y - 1, x + thumb_w, y + th_h], outline=(148, 163, 184), width=1)

    output_sheet.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output_sheet, format="PNG")
    return str(output_sheet.resolve())


def inspect_rendered_pngs(
    png_paths: list[str],
    slide_expectations: list[dict[str, Any]] | None = None,
    pdf_page_texts: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Inspect rendered PNG pixels across BOTH full canvas and authored shape content regions (distinguishing sparse covers from blank decorated templates)."""
    metrics: list[dict[str, Any]] = []
    for idx, p in enumerate(png_paths, start=1):
        with Image.open(p) as im:
            im.load()
            arr = np.asarray(im.convert("L"), dtype=np.uint8)
        bg_med = float(np.median(arr))
        fg_diff = np.abs(arr.astype(np.float32) - bg_med)
        fg_ratio = float(np.mean(fg_diff > 14.0))
        h, w = arr.shape

        exp = slide_expectations[idx - 1] if (slide_expectations and idx - 1 < len(slide_expectations)) else None
        content_ink_ratio = fg_ratio
        if exp and exp.get("content_boxes_norm"):
            region_ratios = []
            for nx0, ny0, nx1, ny1 in exp["content_boxes_norm"]:
                px0, py0 = max(0, int(nx0 * w)), max(0, int(ny0 * h))
                px1, py1 = min(w, max(px0 + 2, int(nx1 * w))), min(h, max(py0 + 2, int(ny1 * h)))
                crop_arr = arr[py0:py1, px0:px1]
                if crop_arr.size > 0:
                    reg_med = float(np.median(crop_arr))
                    reg_fg = float(np.mean(np.abs(crop_arr.astype(np.float32) - reg_med) > 14.0))
                    region_ratios.append(reg_fg)
            if region_ratios:
                content_ink_ratio = max(region_ratios)

        # A sparse cover with a crisp title has strong ink inside its title content box (`content_ink_ratio > 0.012`) even if full-canvas `fg_ratio` is 0.002!
        # Conversely, a blank slide that only has a top/bottom template stripe has `content_ink_ratio == 0.0` inside central content regions.
        if exp is not None:
            if not exp.get("content_boxes_norm"):
                is_non_blank = False
            else:
                is_non_blank = content_ink_ratio > 0.008 or fg_ratio > 0.005
        else:
            is_non_blank = fg_ratio > 0.005

        pdf_txt = pdf_page_texts[idx - 1] if (pdf_page_texts and idx - 1 < len(pdf_page_texts)) else ""
        has_tofu_glyph = ("\ufffd" in pdf_txt) or ("□" in pdf_txt and "□" not in (exp.get("expected_title", "") if exp else ""))
        expected_title = (exp.get("expected_title") or "").strip() if exp else ""
        title_rendered_in_pdf: bool | None = None
        if pdf_page_texts and expected_title:
            probe_tok = expected_title[: min(10, len(expected_title))].strip()
            title_rendered_in_pdf = (probe_tok.lower() in pdf_txt.lower()) if probe_tok else True

        top_rim = float(np.mean(fg_diff[0 : min(3, h), :] > 35.0))
        bottom_rim = float(np.mean(fg_diff[max(0, h - 3) : h, :] > 35.0))
        left_rim = float(np.mean(fg_diff[:, 0 : min(3, w)] > 35.0))
        right_rim = float(np.mean(fg_diff[:, max(0, w - 3) : w] > 35.0))

        metrics.append({
            "slide_number": exp["slide_number"] if exp else idx,
            "rendered_page_index": idx,
            "png_path": p,
            "png_sha256": hashlib.sha256(Path(p).read_bytes()).hexdigest(),
            "width_px": int(w),
            "height_px": int(h),
            "non_white_ratio": round(fg_ratio, 4),
            "content_region_ink_ratio": round(content_ink_ratio, 4),
            "is_visually_non_blank": is_non_blank,
            "title_rendered_in_pdf": title_rendered_in_pdf,
            "has_missing_glyph_tofu": has_tofu_glyph,
            "top_edge_ink_ratio": round(top_rim, 4),
            "bottom_edge_ink_ratio": round(bottom_rim, 4),
            "left_edge_ink_ratio": round(left_rim, 4),
            "right_edge_ink_ratio": round(right_rim, 4),
            "edge_clipping_warning": any(r > 0.25 for r in (top_rim, bottom_rim, left_rim, right_rim)),
        })
    return metrics


def render_deck_previews(
    pptx_path: Path,
    output_pdf: Path,
    previews_dir: Path,
    dpi: int = 160,
    manifest_out: Path | None = None,
    search_roots: list[Path] | None = None,
    time_budget_sec: float = 95.0,
) -> dict[str, Any]:
    """Stage native PDF export separately from PNG rasterization with remaining-time budget and font/glyph checks."""
    t_start = time.monotonic()
    deadline = t_start + max(12.0, float(time_budget_sec))

    expectations = _extract_deck_render_expectations(pptx_path)
    bins = resolve_render_binaries(search_roots)
    office_argv = bins.get("office_renderer_argv")
    pdf_render_argv = bins.get("pdf_render_tool_argv")
    fallback_reason: str | None = None
    rasterizer_fallback_reason: str | None = None
    diagnostic_pdf_path = previews_dir.parent / "diagnostic_preview.pdf"

    is_native = False
    core: dict[str, Any] = {}

    if office_argv:
        stage1_budget = max(5.0, min(60.0, deadline - time.monotonic() - 8.0))
        try:
            _convert_pptx_to_native_pdf(office_argv, pptx_path, output_pdf, timeout_sec=stage1_budget)
            is_native = True
        except Exception as exc:
            fallback_reason = f"office-renderer ({office_argv[0]}) failed during PDF export ({exc}); generated diagnostic_preview.pdf."
            is_native = False

    if is_native:
        # Stage 2: Native PDF is VALID and saved at `output_pdf`! Never overwrite `output_pdf` on rasterizer failure!
        rem_budget = max(5.0, deadline - time.monotonic())
        try:
            rast = _rasterize_valid_native_pdf(output_pdf, pdf_render_argv, previews_dir, dpi=dpi, remaining_budget_sec=rem_budget)
            rasterizer_fallback_reason = rast.get("rasterizer_fallback_reason")
            core = {
                "renderer_tier": "libreoffice_headless",
                "is_diagnostic_fallback_pdf": False,
                "diagnostic_pdf_path": None,
                "pdf_path": str(output_pdf.resolve()),
                **rast,
            }
        except Exception as exc:
            # Even if both pdftoppm AND PyMuPDF pixmap somehow errored, KEEP `output_pdf` untouched (`preserve_existing_valid_pdf=True`)!
            rasterizer_fallback_reason = f"PDF rasterization failed ({exc}); kept valid native PDF and generated geometry PNGs."
            fb = _render_pptx_via_geometry_fallback(
                pptx_path, output_pdf, diagnostic_pdf_path, previews_dir, dpi=dpi, preserve_existing_valid_pdf=True
            )
            core = {
                **fb,
                "renderer_tier": "libreoffice_pdf_with_geometry_png_fallback",
                "is_diagnostic_fallback_pdf": False,
            }
    else:
        if fallback_reason is None:
            fallback_reason = "No working office-renderer (soffice/libreoffice) available on host; generated diagnostic_preview.pdf."
        core = _render_pptx_via_geometry_fallback(
            pptx_path, output_pdf, diagnostic_pdf_path, previews_dir, dpi=dpi, preserve_existing_valid_pdf=False
        )

    contact_sheet = build_contact_sheet(core["png_paths"], previews_dir / "contact_sheet.png")
    exp_slides_for_pages = (
        expectations["visible_slides"]
        if (is_native and len(core["png_paths"]) == len(expectations["visible_slides"]))
        else expectations["all_slides"]
    )
    visual_checks = inspect_rendered_pngs(
        core["png_paths"],
        slide_expectations=exp_slides_for_pages,
        pdf_page_texts=core.get("pdf_page_texts") or None,
    )

    listed_pdf_fonts = core.get("listed_pdf_fonts", [])
    req_fonts = expectations["requested_fonts"]
    missing_requested_fonts = [
        rf for rf in req_fonts
        if listed_pdf_fonts and not any(rf.lower().replace(" ", "") in lf.lower().replace(" ", "") for lf in listed_pdf_fonts)
    ]

    manifest = {
        "source_pptx": str(pptx_path.resolve()),
        "source_pptx_sha256": hashlib.sha256(pptx_path.read_bytes()).hexdigest(),
        "soffice_available": office_argv is not None,
        "office_renderer_binary": bins.get("office_renderer"),
        "office_renderer_argv": office_argv,
        "office_renderer_source": bins.get("office_renderer_source"),
        "pdf_render_tool_argv": pdf_render_argv,
        "probe_warnings": bins.get("probe_warnings", []),
        "pdf_rasterizer": core.get("pdf_rasterizer"),
        "rasterizer_fallback_reason": rasterizer_fallback_reason,
        "native_office_rendered": is_native,
        "is_diagnostic_fallback_pdf": bool(core.get("is_diagnostic_fallback_pdf", False)),
        "diagnostic_pdf_path": core.get("diagnostic_pdf_path"),
        "render_fidelity": "native_office_pdf" if is_native else "diagnostic_geometry_fallback",
        "renderer_tier": core["renderer_tier"],
        "fallback_reason": fallback_reason,
        "pdf_path": core["pdf_path"],
        "pdf_sha256": hashlib.sha256(Path(core["pdf_path"]).read_bytes()).hexdigest() if Path(core["pdf_path"]).is_file() else None,
        "pdf_page_dims_pt": core.get("pdf_page_dims_pt", []),
        "total_pptx_slides": expectations["total_slides"],
        "hidden_slide_numbers": expectations["hidden_slide_numbers"],
        "hidden_slides_skipped_in_pdf": bool(is_native and expectations["hidden_slide_numbers"] and core["page_count"] == len(expectations["visible_slides"])),
        "page_count": core["page_count"],
        "png_paths": core["png_paths"],
        "contact_sheet_png": contact_sheet,
        "contact_sheet_sha256": hashlib.sha256(Path(contact_sheet).read_bytes()).hexdigest() if (contact_sheet and Path(contact_sheet).is_file()) else None,
        "requested_pptx_fonts": req_fonts,
        "listed_pdf_fonts": listed_pdf_fonts,
        "embedded_pdf_fonts": core.get("embedded_pdf_fonts", []),
        "font_substitutions_detected": missing_requested_fonts,
        "font_used_fallback": core.get("font_used"),
        "elapsed_seconds": round(time.monotonic() - t_start, 3),
        "visual_checks": visual_checks,
    }
    m_path = manifest_out or (previews_dir / "render_manifest.json")
    m_path.parent.mkdir(parents=True, exist_ok=True)
    m_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    manifest["manifest_path"] = str(m_path.resolve())
    return manifest


def main() -> int:
    ap = argparse.ArgumentParser(description="Staged PPTX to PDF & PNG preview renderer v4.0")
    ap.add_argument("--pptx", type=Path, required=True)
    ap.add_argument("--pdf", type=Path, required=True)
    ap.add_argument("--previews-dir", type=Path, required=True)
    ap.add_argument("--dpi", type=int, default=160)
    ap.add_argument("--time-budget-sec", type=float, default=95.0)
    ap.add_argument("--manifest-out", type=Path, default=None)
    args = ap.parse_args()

    res = render_deck_previews(
        args.pptx,
        args.pdf,
        args.previews_dir,
        dpi=args.dpi,
        manifest_out=args.manifest_out,
        time_budget_sec=args.time_budget_sec,
    )
    print(
        json.dumps(
            {
                "renderer_tier": res["renderer_tier"],
                "render_fidelity": res["render_fidelity"],
                "native_office_rendered": res["native_office_rendered"],
                "page_count": res["page_count"],
                "pdf_path": res["pdf_path"],
                "contact_sheet_png": res["contact_sheet_png"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
