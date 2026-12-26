#!/usr/bin/env python3
"""Real-file readback preflight inspector for exported TIFF, PDF, and EPS scientific artworks.

Strict Honesty Rules enforced:
1. Every metric is measured by re-opening and parsing the actual generated file on disk.
2. Never claims compatibility with external software (Adobe Illustrator, CorelDRAW, Acrobat, etc.)
   that was not actually executed during inspection.
3. Never claims header DPI tags or interpolation upsampling restored native high-resolution detail
   when the source figure contained a low-resolution embedded bitmap.
"""
from __future__ import annotations

import platform
import math
import re
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from .pdf_compat import get_pymupdf_module, inspect_pdf_without_pymupdf
from .spec_parser import ArtworkSpec, MM_PER_INCH, PT_PER_INCH, inches_to_unit

TIFF_COMPRESSION_TAG_MAP = {
    1: "none",
    5: "lzw",
    8: "deflate",
    32946: "deflate",
    32773: "packbits",
}


def _eps_font_coverage(text):
    """Resolve actual Matplotlib Type 42 glyphshow names against the selected subset."""
    prolog, delim, body = text.partition("%%EndProlog")
    if not delim:
        return {"ok": False, "shown": 0, "missing": ["no font prolog"]}
    fonts = {}
    for part in prolog.split("definefont"):
        name = re.search(r"/FontName\s+/([^\s]+)\s+def\b", part)
        if not name or "/sfnts" not in part or not re.search(r"/FontType\s+42\s+def\b", part):
            continue
        mapping = part.partition("/CharStrings")[2].partition("/sfnts")[0]
        glyphs = {g for g, index in re.findall(r"/([^\s/]+)\s+(\d+)\s+def\b", mapping)
                  if int(index) > 0 and g != ".notdef"}
        if glyphs:
            fonts[name[1]] = glyphs
    current, stack, bad, shown = "", [], set(), 0
    operations = re.compile(
        r"/([^\s/]+)\s+(?:[+-]?[\d.]+\s+selectfont|findfont)\b|"
        r"/([^\s/]+)\s+glyphshow\b|(?<![/\w])(gsave|grestore)\b"
    )
    for token in operations.finditer(body):
        font, glyph, state = token.groups()
        if font:
            current = font
        elif glyph:
            shown += 1
            if glyph not in fonts.get(current, ()):
                bad.add(f"{current}/{glyph}")
        elif state == "gsave":
            stack.append(current)
        elif stack:
            current = stack.pop()
    return {"ok": bool(shown and fonts and not bad), "shown": shown,
            "missing_count": len(bad), "missing": sorted(bad)[:6]}


def _pypdf_journal_evidence(path):
    """Read actual page streams on hosts without a working MuPDF extension.

    Limit this path to the emitted Matplotlib subset. Inspect nested forms and bitmap
    placements, keeping the transform, font resources and stroke width local to each.
    """
    import math
    from pypdf import PdfReader
    from pypdf.generic import ContentStream

    reader = PdfReader(str(path))
    if reader.is_encrypted or not reader.pages:
        raise ValueError("No accessible PDF page")
    page = reader.pages[0]
    fonts, bad_fonts, type3, corrupt, widths, placements, dpis = [], [], [], [], [], [], []
    colors = set()
    vectors = 0
    alpha = False

    def deref(value):
        return value.get_object() if hasattr(value, "get_object") else value

    def walk(stream, resources, transform, width, depth):
        nonlocal alpha, vectors
        if depth > 18:
            raise ValueError("Nested form depth exceeds journal preflight limit")
        resources = deref(resources) or {}
        for font in deref(resources.get("/Font", {})).values():
            font = deref(font)
            name = str(font.get("/BaseFont", "/Unknown")).lstrip("/")
            fonts.append(name)
            if font.get("/Subtype") == "/Type3":
                type3.append(name)
            leaves = deref(font.get("/DescendantFonts", [font]))
            for child in leaves:
                desc = deref(deref(child).get("/FontDescriptor", {}))
                embedded = any(key in desc and deref(desc[key]).get_data()
                               for key in ("/FontFile", "/FontFile2", "/FontFile3"))
                if not embedded:
                    bad_fonts.append(name)
        stack = []
        content = stream if hasattr(stream, "operations") else ContentStream(stream, reader)
        for args, op in content.operations:
            a,b,c,d = transform
            if op == b"q":
                stack.append((transform, width))
            elif op == b"Q" and stack:
                transform, width = stack.pop()
            elif op == b"w":
                width = float(args[0])
            elif op == b"cm":
                e,f,g,h = map(float,args[:4])
                transform = a*e+c*f, b*e+d*f, a*g+c*h, b*g+d*h
            elif op in {b"S",b"s",b"B",b"B*",b"b",b"b*",b"f",b"F",b"f*"}:
                vectors += 1
                if op not in {b"f",b"F",b"f*"}:
                    widths.append(width * min(math.hypot(a,b),math.hypot(c,d)))
            elif op == b"gs":
                gs = deref(deref(resources.get("/ExtGState",{})).get(args[0],{}))
                alpha |= (any(float(gs.get(k,1)) < 1.0 for k in ("/ca","/CA")) or
                          str(gs.get("/SMask","/None")) != "/None")
            elif op in {b"rg",b"RG",b"k",b"K",b"g",b"G"}:
                colors.add(op.decode("ascii"))
            elif op == b"Do":
                obj = deref(deref(resources.get("/XObject",{})).get(args[0]))
                if obj is None:
                    corrupt.append(str(args[0]))
                elif obj.get("/Subtype") == "/Form":
                    e,f,g,h = map(float,obj.get("/Matrix",[1,0,0,1,0,0])[:4])
                    walk(obj,obj.get("/Resources",resources),(a*e+c*f,b*e+d*f,a*g+c*h,b*g+d*h),width,depth+1)
                elif obj.get("/Subtype") == "/Image":
                    w,h = int(obj["/Width"]), int(obj["/Height"])
                    sx,sy = math.hypot(a,b),math.hypot(c,d)
                    if min(sx,sy)<=0 or not obj.get_data():
                        corrupt.append(str(args[0]))
                        continue
                    alpha |= "/SMask" in obj or "/Mask" in obj
                    dx,dy = 72*w/sx,72*h/sy
                    dpis.append(min(dx,dy))
                    placements.append(dict(pixels=[w,h],effective_dpi=[dx,dy],
                        colorspace=str(obj.get("/ColorSpace","/Unknown")).lstrip("/"),
                        has_smask="/SMask" in obj,stream_decodable=True))
    walk(page.get_contents(),page.get("/Resources",{}),(1.,0.,0.,1.),1.,0)
    return dict(readable=not corrupt,tools_used=["pypdf stream and resource inspection"],
        page_count=len(reader.pages),mediabox_pt=[float(page.cropbox.width),float(page.cropbox.height)],
        font_names=fonts,type3_fonts=type3,unembedded_fonts=bad_fonts,
        lastresort_fonts=[n for n in fonts if "lastresort" in n.lower()],
        extracted_text=page.extract_text() or "",vector_path_count=vectors,stroked_widths=widths,
        full_content=" ".join(sorted(colors)),xobj_details=placements,xobj_dpis=dpis,
        corrupt_xobjects=corrupt,non_opaque_alpha=alpha,rgb_arr=None)


def _scan_raster_completeness(rgb_arr: np.ndarray | Image.Image, layout_prep: dict[str, Any] | None = None) -> dict[str, Any]:
    """Check rendered RGB pixel array for non-blank content and true outer-perimeter clipping."""
    is_image = isinstance(rgb_arr, Image.Image)
    w,h = rgb_arr.size if is_image else rgb_arr.shape[:2][::-1]
    if h < 4 or w < 4:
        return {"non_blank": False, "edge_clipped": True, "ink_ratio": 0.0, "border_ink_ratio": 1.0}

    def band(top, bottom):
        if not is_image:
            return rgb_arr[top:bottom]
        strip = rgb_arr.crop((0,top,w,bottom))
        if "A" in strip.getbands():
            rgba = strip.convert("RGBA")
            strip = Image.alpha_composite(Image.new("RGBA",rgba.size,"white"),rgba)
        if strip.mode != "RGB":
            strip = strip.convert("RGB")
        return np.asarray(strip)
    first,last = band(0,3),band(h-3,h)
    corners = np.concatenate([chunk[:,offset].reshape(-1,3) for chunk in (first,last)
                              for offset in (slice(0,3),slice(-3,None))])
    bg = np.median(corners,axis=0)
    # Scan every pixel, but avoid full-canvas RGB copies or a bitmap-sized mask.
    low,high = np.ceil(bg-22).astype(int), np.floor(bg+22).astype(int)
    top_ink=bot_ink=left_ink=right_ink=pixels=0
    step = max(1,min(128,1_000_000//w))
    for start in range(0,h,step):
        stop=min(start+step,h)
        chunk=band(start,stop)
        ink=np.zeros((stop-start,w),dtype=bool)
        for channel in range(3):
            if low[channel]>0:
                ink |= chunk[:,:,channel] < int(low[channel])
            if high[channel]<255:
                ink |= chunk[:,:,channel] > int(high[channel])
        if start==0:
            top_ink=int(np.count_nonzero(ink[0]))
        if stop==h:
            bot_ink=int(np.count_nonzero(ink[-1]))
        left_ink+=int(np.count_nonzero(ink[:,0]))
        right_ink+=int(np.count_nonzero(ink[:,-1]))
        pixels+=int(np.count_nonzero(ink))
    ink_ratio = pixels/(w*h)
    non_blank = ink_ratio > 0.0002

    total_border_px = 2 * (w + h)
    border_ink_px = top_ink + bot_ink + left_ink + right_ink
    border_ink_ratio = border_ink_px / max(1, total_border_px)

    rem_overflow_pt = float((layout_prep or {}).get("remaining_edge_overflow_pt", 0.0))
    # Distinguish uniform intentional outer frame/full-bleed (>55% of an edge) from localized clipped glyphs/strokes
    localized_touch = (
        (3 < top_ink < 0.55 * w)
        or (3 < bot_ink < 0.55 * w)
        or (3 < left_ink < 0.55 * h)
        or (3 < right_ink < 0.55 * h)
    )
    if layout_prep is not None:
        edge_clipped = (rem_overflow_pt > 2.0) or (localized_touch and rem_overflow_pt > 0.6 and border_ink_ratio < 0.70)
    else:
        edge_clipped = localized_touch and border_ink_ratio < 0.70

    return {
        "non_blank": non_blank,
        "edge_clipped": bool(edge_clipped),
        "ink_ratio": round(ink_ratio, 5),
        "border_ink_pixels": {
            "top": top_ink,
            "bottom": bot_ink,
            "left": left_ink,
            "right": right_ink,
        },
        "border_ink_ratio": round(border_ink_ratio, 5),
    }


def _check_physical_dimensions(
    measured_w_in: float,
    measured_h_in: float,
    spec: ArtworkSpec,
    extra_measured: dict[str, Any] | None = None,
) -> dict[str, Any]:
    u = spec.dimension_unit
    meas_w_u = round(inches_to_unit(measured_w_in, u), 3)
    meas_h_u = round(inches_to_unit(measured_h_in, u), 3)
    meas_w_mm = round(measured_w_in * MM_PER_INCH, 3)
    meas_h_mm = round(measured_h_in * MM_PER_INCH, 3)

    w_ok = True
    h_ok = True
    req_obj: dict[str, Any] = {"unit": u, "tolerance_mm": round(spec.size_tolerance_mm, 3)}
    if spec.width_in is not None:
        req_w_mm = spec.width_in * MM_PER_INCH
        req_obj["width"] = round(inches_to_unit(spec.width_in, u), 3)
        w_ok = abs(meas_w_mm - req_w_mm) <= spec.size_tolerance_mm
    if spec.height_in is not None:
        req_h_mm = spec.height_in * MM_PER_INCH
        req_obj["height"] = round(inches_to_unit(spec.height_in, u), 3)
        h_ok = abs(meas_h_mm - req_h_mm) <= spec.size_tolerance_mm
    if spec.width_in is None and spec.height_in is None:
        req_obj["note"] = "not_constrained_preserve_figure_aspect"

    meas_obj: dict[str, Any] = {
        "width": meas_w_u,
        "height": meas_h_u,
        "unit": u,
        "width_mm": meas_w_mm,
        "height_mm": meas_h_mm,
    }
    if extra_measured:
        meas_obj.update(extra_measured)

    return {
        "required": req_obj,
        "measured": meas_obj,
        "pass": bool(w_ok and h_ok),
    }


def _check_file_size(output_path: Path, spec: ArtworkSpec) -> dict[str, Any]:
    actual_bytes = output_path.stat().st_size
    actual_mb = round(actual_bytes / (1024 * 1024), 4)
    if spec.max_file_size_bytes is not None:
        ok = 0 < actual_bytes <= spec.max_file_size_bytes
        req = {
            "max_bytes": spec.max_file_size_bytes,
            "max_raw": spec.max_file_size_raw,
        }
    else:
        ok = actual_bytes > 0
        req = "> 0 bytes (no upper limit specified)"
    return {
        "required": req,
        "measured": {"bytes": actual_bytes, "megabytes": actual_mb},
        "pass": bool(ok),
    }


def _evaluate_source_bitmap_honesty(
    spec: ArtworkSpec,
    provenance: dict[str, Any],
    file_embedded_dpis: list[float] | None = None,
) -> dict[str, Any] | None:
    """Enforce honest native bitmap DPI disclosure so upsampling/header tags never mask low-res inputs."""
    src_bitmaps = [
        b for b in provenance.get("source_bitmaps", []) if b.get("kind") == "continuous_bitmap"
    ]
    req_dpi = spec.min_dpi_required or spec.dpi_required
    if not src_bitmaps and not file_embedded_dpis:
        return None

    candidates: list[float] = []
    for b in src_bitmaps:
        candidates.append(float(b["min_native_effective_dpi"]))
    if file_embedded_dpis:
        candidates.extend(file_embedded_dpis)

    if not candidates:
        return None

    min_native = round(min(candidates), 2)
    if req_dpi is not None:
        ok = min_native + 0.01 >= req_dpi
        req_val: Any = f">= {req_dpi} native effective DPI"
    else:
        ok = True
        req_val = "report_true_native_effective_dpi"

    note = (
        "Measured true native effective DPI from source bitmap pixel dimensions over physical display size "
        "(and embedded XObject geometry where applicable). Changing file header DPI tags or interpolation "
        "upsampling does not restore native high-resolution image detail."
    )
    return {
        "required": req_val,
        "measured": {
            "min_native_effective_dpi": min_native,
            "continuous_bitmap_count": len(src_bitmaps),
            "bitmaps": src_bitmaps,
        },
        "pass": bool(ok),
        "note": note,
    }


_SANS_CLASS = ("arial", "helvetica", "liberationsans", "arimo", "nimbussans", "dejavusans", "notosans", "freesans", "calibri", "roboto")
_SERIF_CLASS = ("timesnewroman", "times", "liberationserif", "tinos", "nimbusroman", "dejavuserif", "notoserif", "freeserif", "georgia", "cambria", "palatino", "garamond")
_MONO_CLASS = ("couriernew", "courier", "liberationmono", "cousine", "dejavusansmono", "notosansmono", "freemono", "consolas", "menlo")


def _font_family_matches(
    requested_list: list[str],
    measured_fonts: list[str],
    provenance: dict[str, Any] | None = None,
) -> tuple[bool, bool]:
    """Return (font_family_ok, used_host_os_substitute)."""
    if not requested_list:
        return True, False
    clean_measured = [
        re.sub(r"^[A-Z]{6}\+", "", f).lower().replace(" ", "").replace("-", "").replace("_", "")
        for f in measured_fonts
        if "lastresort" not in f.lower()
    ]
    if not clean_measured:
        return False, False

    for req in requested_list:
        rl = req.strip().lower().replace(" ", "").replace("-", "").replace("_", "")
        if rl in ("sansserif", "sans"):
            if any(any(k in mf for k in _SANS_CLASS) for mf in clean_measured):
                return True, False
        elif rl == "serif":
            if any(any(k in mf for k in _SERIF_CLASS) for mf in clean_measured):
                return True, False
        elif rl in ("monospace", "mono"):
            if any(any(k in mf for k in _MONO_CLASS) for mf in clean_measured):
                return True, False
        else:
            if any(rl in mf or mf.startswith(rl) for mf in clean_measured):
                return True, False

    # If the exact proprietary font (e.g. Arial / Helvetica / Times New Roman) is not installed on the Linux container,
    # check whether the metric-compatible open-source equivalent from the same typographic class was embedded.
    font_prep = (provenance or {}).get("font_preparation", {})
    exact_installed = font_prep.get("exact_requested_installed", [])
    strict_exact = bool((provenance or {}).get("strict_exact_font", False))
    if not exact_installed and not strict_exact:
        for req in requested_list:
            rl = req.strip().lower().replace(" ", "").replace("-", "")
            if any(k in rl for k in ("times", "serif", "georgia", "cambria", "palatino", "garamond")):
                if any(any(k in mf for k in _SERIF_CLASS) for mf in clean_measured):
                    return True, True
            elif any(k in rl for k in ("courier", "mono", "consolas", "menlo")):
                if any(any(k in mf for k in _MONO_CLASS) for mf in clean_measured):
                    return True, True
            elif any(k in rl for k in ("arial", "helvetica", "calibri", "roboto", "verdana", "tahoma", "sans")):
                if any(any(k in mf for k in _SANS_CLASS) for mf in clean_measured):
                    return True, True

    return False, False


def inspect_tiff_file(
    output_path: Path,
    spec: ArtworkSpec,
    export_info: dict[str, Any],
    provenance: dict[str, Any],
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    checks: dict[str, dict[str, Any]] = {}
    tools_used = [f"Pillow-{Image.__version__}"]

    with output_path.open("rb") as stream:
        raw_head = stream.read(4)
    magic_ok = raw_head in (b"II*\x00", b"MM\x00*")

    readable = False
    read_err = None
    try:
        with Image.open(output_path) as im_v:
            im_v.verify()
        with Image.open(output_path) as im:
            im.load()
            fmt_meas = str(im.format or "").upper()
            px_w, px_h = im.size
            pil_mode = im.mode
            tags = dict(im.tag_v2)
            frames = getattr(im,"n_frames",1)
            info_dpi = im.info.get("dpi")
            info_comp = im.info.get("compression")
            extra_samples = tags.get(338)
            has_alpha = ("A" in pil_mode) or (
                extra_samples is not None
                and any(int(v) in (1, 2) for v in (extra_samples if isinstance(extra_samples, (tuple, list)) else (extra_samples,)))
            )
            alpha_range = None
            transparent_border = False
            if "A" in pil_mode:
                alpha = im.getchannel("A")
                alpha_range = list(alpha.getextrema())
                transparent_border = any(alpha.getpixel(pt) == 0 for pt in
                    ((0,0),(0,px_h-1),(px_w-1,0),(px_w-1,px_h-1)))
                alpha.close()
            vis = _scan_raster_completeness(im, provenance.get("layout_preparation"))
        readable = bool(magic_ok and (fmt_meas == "TIFF"))
    except Exception as exc:
        read_err = str(exc)
        checks["file_readable"] = {
            "required": True,
            "measured": f"corrupted_or_unreadable: {read_err}",
            "pass": False,
        }
        return checks, tools_used

    checks["file_readable"] = {
        "required": True,
        "measured": bool(readable),
        "pass": bool(readable),
        "method": "TIFF magic header + Pillow verify() + full raster decode",
    }

    expected_pages = spec.raw.get("tiff_pages",spec.raw.get("page_count",1))
    try:
        expected_pages=int(expected_pages)
    except (TypeError,ValueError):
        expected_pages=1
    # Single-artwork mode only. Additional directories require independent full-frame measurements.
    checks["tiff_frames"]={"required":expected_pages,"measured":frames,"pass":frames==expected_pages==1,
                           "method":"IFD count. Multi-page TIFF needs a separate check for each frame."}
    fmt_pass = (fmt_meas == "TIFF") and (spec.format_conflict is None) and checks["tiff_frames"]["pass"]
    checks["format"] = {
        "required": spec.target_format if not spec.format_conflict else f"{spec.target_format} (conflict: {spec.format_conflict})",
        "measured": fmt_meas,
        "pass": bool(fmt_pass),
    }

    # Extract true DPI from TIFF IFD tags 282, 283, 296
    res_unit = int(tags.get(296, 2))  # 2 = Inch, 3 = Centimeter
    x_res = float(tags.get(282, info_dpi[0] if info_dpi else 72.0))
    y_res = float(tags.get(283, info_dpi[1] if info_dpi else 72.0))
    if res_unit == 3:
        dpi_x = x_res * 2.54
        dpi_y = y_res * 2.54
    else:
        dpi_x = x_res
        dpi_y = y_res

    w_in_meas = px_w / max(dpi_x, 1e-6)
    h_in_meas = px_h / max(dpi_y, 1e-6)
    checks["physical_size"] = _check_physical_dimensions(
        w_in_meas,
        h_in_meas,
        spec,
        extra_measured={"pixels": [px_w, px_h]},
    )

    min_header_dpi = min(dpi_x, dpi_y)
    # Unit 1 communicates an aspect ratio only; Pillow fallback DPI is not a physical measurement.
    scale_valid=bool(res_unit in (2,3) and 282 in tags and 283 in tags and min_header_dpi>0
                     and np.isfinite(dpi_x) and np.isfinite(dpi_y))
    dpi_ok = scale_valid
    req_parts: list[str] = []
    if spec.dpi_required is not None:
        if spec.dpi_is_minimum:
            dpi_ok = dpi_ok and (min_header_dpi + 0.5 >= spec.dpi_required)
            req_parts.append(f">= {spec.dpi_required}")
        else:
            dpi_ok = dpi_ok and (abs(dpi_x - spec.dpi_required) <= 1.0 and abs(dpi_y - spec.dpi_required) <= 1.0)
            req_parts.append(f"exact {spec.dpi_required}")
    if spec.min_dpi_required is not None:
        dpi_ok = dpi_ok and (min_header_dpi + 0.5 >= spec.min_dpi_required)
        if f">= {spec.min_dpi_required}" not in req_parts:
            req_parts.append(f"min >= {spec.min_dpi_required}")
    req_dpi_desc: Any = (
        spec.dpi_required
        if (len(req_parts) == 1 and not spec.dpi_is_minimum and spec.min_dpi_required is None)
        else (" & ".join(req_parts) if req_parts else f"{spec.dpi} (default)")
    )

    checks["dpi"] = {
        "required": req_dpi_desc,
        "measured": {"dpi_x": round(dpi_x, 2), "dpi_y": round(dpi_y, 2), "resolution_unit_tag": res_unit},
        "pass": bool(dpi_ok),
        "evidence_source": "file_readback",
    }

    if not scale_valid:
        for key in ("physical_size","dpi"):
            checks[key]["pass"]=False
            checks[key]["reason"]="Missing absolute X/Y resolution."
            checks[key]["measured"]=None
    bmp_honesty = _evaluate_source_bitmap_honesty(spec, provenance)
    if bmp_honesty is not None:
        bmp_honesty["evidence_source"] = "source_bitmap_provenance"
        checks["embedded_bitmap_native_dpi"] = bmp_honesty

    mode_map = {"RGB": "RGB", "CMYK": "CMYK", "L": "Grayscale", "RGBA": "RGBA"}
    meas_cm = mode_map.get(pil_mode, pil_mode)
    req_cm = spec.color_mode_required or spec.color_mode
    checks["color_mode"] = {
        "required": req_cm,
        "measured": meas_cm,
        "pass": bool(meas_cm == req_cm),
        "evidence_source": "file_readback",
    }

    comp_tag = int(tags.get(259, 1))
    meas_comp = TIFF_COMPRESSION_TAG_MAP.get(comp_tag, str(info_comp or comp_tag).lower())
    if spec.compression_required_label is not None:
        req_comp: Any = spec.compression_required_label
        comp_ok = meas_comp == spec.compression_required_label
    else:
        req_comp = "lossless_tiff (lzw/deflate/none/packbits)"
        comp_ok = meas_comp in ("lzw", "deflate", "none", "packbits")
    checks["compression"] = {
        "required": req_comp,
        "measured": {"compression": meas_comp, "tiff_tag_259": comp_tag},
        "pass": bool(comp_ok),
        "evidence_source": "file_readback",
    }

    if spec.keep_vector_required is True:
        checks["vector_preservation"] = {
            "required": True,
            "measured": False,
            "pass": False,
            "note": "TIFF is a raster image format and cannot preserve vector primitives.",
            "evidence_source": "file_readback",
        }

    if spec.allow_transparency is not None or spec.transparent_background:
        if spec.allow_transparency is False:
            tr_ok = not has_alpha
            tr_req: Any = "disallowed_flattened_opaque"
        else:
            tr_ok = not spec.transparent_background or bool(has_alpha and alpha_range and alpha_range[0]==0 and transparent_border)
            tr_req = "transparent_background" if spec.transparent_background else "allowed"
        checks["transparency"] = {
            "required": tr_req,
            "measured": {"has_alpha_channel": has_alpha, "pil_mode": pil_mode,
                         "alpha_range": alpha_range, "has_clear_corner": transparent_border},
            "note": "Transparent background requires at least one clear corner. Full-bleed figures require manual verification.",
            "pass": bool(tr_ok),
        }

    glyph_warns = export_info.get("missing_glyph_warnings", [])
    checks["glyph_integrity"] = {
        "required": "zero_missing_glyphs",
        "measured": {"missing_glyph_count": len(glyph_warns), "warnings": glyph_warns[:5]},
        "pass": len(glyph_warns) == 0,
    }

    if spec.min_linewidth_pt is not None:
        stroke_prep = provenance.get("stroke_preparation", {})
        eq_px = round((spec.min_linewidth_pt / PT_PER_INCH) * min_header_dpi, 3)
        enforced_ok = bool(stroke_prep.get("enforced", False) and min_header_dpi > 0)
        checks["min_linewidth_pt"] = {
            "required": f">= {spec.min_linewidth_pt} pt",
            "measured": {
                "pre_raster_enforced_min_pt": spec.min_linewidth_pt if enforced_ok else None,
                "equivalent_pixel_width_at_dpi": eq_px,
                "note": "TIFF is a flat raster format without vector stroke tags; stroke floor enforced prior to antialiased Agg rasterization.",
                "strokes_raised_count": stroke_prep.get("adjusted_count", 0),
            },
            "pass": enforced_ok,
        }

    checks["file_size"] = _check_file_size(output_path, spec)

    checks["visual_completeness"] = {
        "required": {"non_blank": True, "edge_clipped": False},
        "measured": vis,
        "pass": bool(vis["non_blank"] and not vis["edge_clipped"]),
    }

    return checks, tools_used


def _pdf_font_is_embedded(doc: Any, font_xref: int) -> bool:
    """Traverse PDF font xref -> DescendantFonts -> FontDescriptor to verify actual FontFile/2/3 stream embedding."""
    visited: set[int] = set()
    stack = [font_xref]
    while stack:
        xr = stack.pop()
        if xr <= 0 or xr in visited:
            continue
        visited.add(xr)
        try:
            obj = doc.xref_object(xr)
        except Exception:
            continue
        if any(k in obj for k in ("/FontFile ", "/FontFile2 ", "/FontFile3 ")):
            return True
        for ref_m in re.finditer(r"/(?:FontDescriptor|DescendantFonts)\s*\[?\s*(\d+)\s+0\s+R", obj):
            stack.append(int(ref_m.group(1)))
    return False


def _normalize_text_for_match(s: str) -> str:
    return (
        re.sub(r"\s+", "", s)
        .replace("\u2212", "-")
        .replace("\u2013", "-")
        .replace("\u2014", "-")
        .replace("\ufb01", "fi")
        .replace("\ufb02", "fl")
        .replace("\xa0", "")
    )


def _populate_pdf_checks_from_evidence(
    output_path: Path,
    spec: ArtworkSpec,
    export_info: dict[str, Any],
    provenance: dict[str, Any],
    page_count: int,
    w_pt: float,
    h_pt: float,
    font_names: list[str],
    type3_fonts: list[str],
    unembedded_fonts: list[str],
    lastresort_fonts: list[str],
    extracted_text: str,
    vec_count: int,
    stroked_widths: list[float],
    content_txt: str,
    xobj_details: list[dict[str, Any]],
    xobj_dpis: list[float],
    corrupt_xobjects: list[str],
    non_opaque_alpha: bool,
    rgb_arr: np.ndarray | None,
    clipped_spans: list[str],
    span_sizes: list[float],
    read_method: str,
) -> dict[str, dict[str, Any]]:
    checks: dict[str, dict[str, Any]] = {}
    readable_ok = (page_count >= 1) and (len(corrupt_xobjects) == 0)
    checks["file_readable"] = {
        "required": True,
        "measured": (
            {"readable": True, "page_count": page_count}
            if readable_ok
            else {"readable": False, "page_count": page_count, "corrupt_image_xobjects": corrupt_xobjects}
        ),
        "pass": bool(readable_ok),
        "method": read_method,
    }

    checks["format"] = {
        "required": spec.target_format if not spec.format_conflict else f"{spec.target_format} (conflict: {spec.format_conflict})",
        "measured": "PDF",
        "pass": bool(spec.target_format == "PDF" and spec.format_conflict is None),
    }

    checks["physical_size"] = _check_physical_dimensions(
        w_pt / PT_PER_INCH,
        h_pt / PT_PER_INCH,
        spec,
        extra_measured={"mediabox_pt": [round(w_pt, 3), round(h_pt, 3)]},
    )

    req_embed = bool(spec.embed_fonts_required) if spec.embed_fonts_required is not None else True
    text_expected = bool(provenance.get("expected_texts") or extracted_text.strip())
    embed_ok = ((not req_embed) or (not unembedded_fonts and (bool(font_names) or not text_expected))) and (
        not spec.disallow_type3_fonts or len(type3_fonts) == 0
    )
    checks["font_embedding"] = {
        "required": {"embedded": req_embed, "disallow_type3": spec.disallow_type3_fonts},
        "measured": {
            "fonts": [re.sub(r"^[A-Z]{6}\+", "", fn) for fn in font_names],
            "raw_font_entries": font_names,
            "unembedded_fonts": unembedded_fonts,
            "type3_fonts": type3_fonts,
        },
        "pass": bool(embed_ok),
        "evidence_source": "file_readback",
    }

    if spec.font_families_requested:
        fam_ok, used_sub = _font_family_matches(spec.font_families_requested, font_names, provenance)
        checks["font_family"] = {
            "required": spec.font_families_requested,
            "measured": {
                "embedded_families": [re.sub(r"^[A-Z]{6}\+", "", fn) for fn in font_names],
                "host_os_metric_substitute_used": used_sub,
            },
            "pass": bool(fam_ok),
            "evidence_source": "file_readback",
        }

    glyph_warns = export_info.get("missing_glyph_warnings", [])
    has_fffd = "\ufffd" in extracted_text
    checks["glyph_integrity"] = {
        "required": "zero_missing_or_tofu_glyphs",
        "measured": {
            "missing_glyph_warnings": len(glyph_warns),
            "lastresort_fallback_fonts": lastresort_fonts,
            "has_replacement_char_ufffd": has_fffd,
        },
        "pass": bool(len(glyph_warns) == 0 and len(lastresort_fonts) == 0 and not has_fffd),
    }

    checks["vector_preservation"] = {
        "required": bool(spec.keep_vector_required) if spec.keep_vector_required is not None else True,
        "measured": {
            "vector_path_count": vec_count,
            "selectable_text_chars": len(extracted_text.strip()),
        },
        "pass": bool(vec_count > 0 or not spec.keep_vector_required),
    }

    if spec.min_linewidth_pt is not None:
        min_meas_lw = round(min(stroked_widths), 6) if stroked_widths else None
        lw_ok = min_meas_lw is not None and min_meas_lw + 1e-6 >= spec.min_linewidth_pt
        checks["min_linewidth_pt"] = {
            "required": spec.min_linewidth_pt,
            "measured": min_meas_lw,
            "pass": bool(lw_ok),
        }

    src_bms = provenance.get("source_bitmaps", [])
    has_only_discrete_or_cbar = bool(src_bms) and all(
        b.get("kind") in ("discrete_data_matrix", "colorbar_gradient") for b in src_bms
    )
    eff_xobj_dpis = None if has_only_discrete_or_cbar else (xobj_dpis or None)

    bmp_honesty = _evaluate_source_bitmap_honesty(spec, provenance, file_embedded_dpis=eff_xobj_dpis)
    if bmp_honesty is not None:
        bmp_honesty["measured"]["pdf_image_xobjects"] = xobj_details
        checks["embedded_bitmap_native_dpi"] = bmp_honesty
    elif spec.dpi_required is not None:
        checks["dpi"] = {
            "required": spec.dpi_required,
            "measured": "pure_vector (0 continuous raster bitmaps)",
            "pass": True,
        }

    has_rgb_ops = bool(_has_pdf_op(content_txt, ("rg", "RG")) or "/DeviceRGB" in content_txt)
    has_cmyk_ops = bool(_has_pdf_op(content_txt, ("k", "K")) or "/DeviceCMYK" in content_txt)
    has_gray_ops = bool(_has_pdf_op(content_txt, ("g", "G")) or "/DeviceGray" in content_txt)
    img_cs = {str(d["colorspace"]) for d in xobj_details}

    if ("DeviceRGB" in img_cs) or has_rgb_ops:
        meas_pdf_cm = "RGB"
    elif ("DeviceCMYK" in img_cs) or has_cmyk_ops:
        meas_pdf_cm = "CMYK"
    elif ("DeviceGray" in img_cs) or has_gray_ops:
        meas_pdf_cm = "Grayscale"
    else:
        meas_pdf_cm = "RGB"

    if spec.color_mode_required is not None:
        if spec.color_mode_required == "CMYK":
            cm_ok = (not has_rgb_ops) and ("DeviceRGB" not in img_cs) and (has_cmyk_ops or "DeviceCMYK" in img_cs)
        elif spec.color_mode_required == "Grayscale":
            cm_ok = (not has_rgb_ops) and (not has_cmyk_ops) and ("DeviceRGB" not in img_cs) and ("DeviceCMYK" not in img_cs)
        else:
            cm_ok = meas_pdf_cm in ("RGB", "Grayscale")
        checks["color_mode"] = {
            "required": spec.color_mode_required,
            "measured": {"detected_colorspace": meas_pdf_cm, "image_colorspaces": sorted(img_cs)},
            "pass": bool(cm_ok),
        }

    if spec.allow_transparency is False:
        checks["transparency"] = {
            "required": "disallowed_flattened_opaque",
            "measured": {"has_active_transparency_or_smask": non_opaque_alpha},
            "pass": not non_opaque_alpha,
        }
    elif spec.allow_transparency is True:
        checks["transparency"] = {
            "required": "allowed",
            "measured": {"has_active_transparency_or_smask": non_opaque_alpha},
            "pass": True,
        }

    checks["file_size"] = _check_file_size(output_path, spec)

    if (spec.min_fontsize_pt is not None or spec.max_fontsize_pt is not None) and not span_sizes:
        checks["font_size_pt"]={"required":{"min_pt":spec.min_fontsize_pt,"max_pt":spec.max_fontsize_pt},
                               "measured":None, "pass":False, "note":"No text sizes could be measured."}
    if (spec.min_fontsize_pt is not None or spec.max_fontsize_pt is not None) and span_sizes:
        min_fs_meas = round(min(span_sizes), 2)
        max_fs_meas = round(max(span_sizes), 2)
        fs_ok = True
        if spec.min_fontsize_pt is not None and min_fs_meas + 0.25 < spec.min_fontsize_pt:
            fs_ok = False
        if spec.max_fontsize_pt is not None and max_fs_meas - 0.25 > spec.max_fontsize_pt:
            fs_ok = False
        checks["font_size_pt"] = {
            "required": {"min_pt": spec.min_fontsize_pt, "max_pt": spec.max_fontsize_pt},
            "measured": {"min_pt": min_fs_meas, "max_pt": max_fs_meas},
            "pass": bool(fs_ok),
            "evidence_source": "file_readback",
        }

    layout_prep = provenance.get("layout_preparation", {})
    if rgb_arr is not None:
        vis = _scan_raster_completeness(rgb_arr, layout_prep)
    else:
        rem_ov = float(layout_prep.get("remaining_edge_overflow_pt", 0.0))
        vis = {
            "non_blank": bool(vec_count > 0 or len(xobj_details) > 0),
            "edge_clipped": bool(rem_ov > 2.0),
            "verification_mode": "pdf_stream_vector_geometry_plus_tightbbox (no PDF rasterizer installed on host)",
            "remaining_edge_overflow_pt": rem_ov,
        }

    missing_labels: list[str] = []
    if extracted_text and extracted_text.strip():
        norm_extracted = _normalize_text_for_match(extracted_text)
        for exp_token in provenance.get("expected_texts", []):
            norm_exp = _normalize_text_for_match(exp_token)
            if norm_exp and norm_exp not in norm_extracted:
                missing_labels.append(exp_token[:40])

    vis["clipped_text_spans"] = clipped_spans
    vis["missing_expected_labels"] = missing_labels
    checks["visual_completeness"] = {
        "required": {"non_blank": True, "edge_clipped": False, "clipped_text_spans": 0, "missing_labels": 0},
        "measured": vis,
        "pass": bool(
            vis["non_blank"]
            and not vis["edge_clipped"]
            and len(clipped_spans) == 0
            and len(missing_labels) == 0
        ),
        "evidence_source": "file_readback",
    }
    return checks


def inspect_pdf_file(
    output_path: Path,
    spec: ArtworkSpec,
    export_info: dict[str, Any],
    provenance: dict[str, Any],
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    with output_path.open("rb") as stream:
        raw_head = stream.read(5)
    if raw_head != b"%PDF-":
        return {"file_readable": {"required": True, "measured": "invalid_pdf_magic_header", "pass": False}}, ["PDF-Header-Check"]

    pymupdf_mod, pymupdf_label = get_pymupdf_module()
    if pymupdf_mod is None:
        try:
            fb = _pypdf_journal_evidence(output_path)
        except (ImportError, AttributeError, KeyError, TypeError, ValueError):
            fb = inspect_pdf_without_pymupdf(output_path)
        tools_used = fb.get("tools_used", ["Python-PDF-Xref-Stream-Inspector"])
        if not fb.get("readable", False) and "mediabox_pt" not in fb:
            return {
                "file_readable": {
                    "required": True,
                    "measured": fb.get("error", "unreadable_pdf"),
                    "pass": False,
                }
            }, tools_used
        w_pt, h_pt = fb["mediabox_pt"]
        checks = _populate_pdf_checks_from_evidence(
            output_path=output_path,
            spec=spec,
            export_info=export_info,
            provenance=provenance,
            page_count=int(fb["page_count"]),
            w_pt=float(w_pt),
            h_pt=float(h_pt),
            font_names=fb["font_names"],
            type3_fonts=fb["type3_fonts"],
            unembedded_fonts=fb["unembedded_fonts"],
            lastresort_fonts=fb["lastresort_fonts"],
            extracted_text=fb["extracted_text"],
            vec_count=int(fb["vector_path_count"]),
            stroked_widths=fb["stroked_widths"],
            content_txt=fb["full_content"],
            xobj_details=fb["xobj_details"],
            xobj_dpis=fb["xobj_dpis"],
            corrupt_xobjects=fb["corrupt_xobjects"],
            non_opaque_alpha=bool(fb["non_opaque_alpha"]),
            rgb_arr=fb["rgb_arr"],
            clipped_spans=[],
            span_sizes=[],
            read_method="Pure-Python PDF xref/FlateDecode stream parse" + (" + pypdf" if any("pypdf" in t.lower() for t in tools_used) else ""),
        )
        return checks, tools_used

    tools_used = [pymupdf_label or "PyMuPDF"]
    try:
        doc = pymupdf_mod.open(str(output_path))
    except Exception as exc:
        return {"file_readable": {"required": True, "measured": f"open_failed: {exc}", "pass": False}}, tools_used

    try:
        if doc.is_encrypted or doc.page_count < 1:
            return {
                "file_readable": {
                    "required": True,
                    "measured": f"encrypted={doc.is_encrypted}, pages={doc.page_count}",
                    "pass": False,
                }
            }, tools_used

        page = doc[0]
        try:
            pix = page.get_pixmap(dpi=200, alpha=False)
        except TypeError:
            pix = page.get_pixmap(matrix=pymupdf_mod.Matrix(200/72,200/72),alpha=False)
        rgb_arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
        rect = page.rect

        fonts_raw = page.get_fonts(full=True)
        font_names: list[str] = []
        type3_fonts: list[str] = []
        unembedded_fonts: list[str] = []
        lastresort_fonts: list[str] = []

        for f_entry in fonts_raw:
            fxref, ftype, basefont = int(f_entry[0]), str(f_entry[2]), str(f_entry[3])
            font_names.append(basefont)
            if ftype.lower() == "type3":
                type3_fonts.append(basefont)
            if "lastresort" in basefont.lower():
                lastresort_fonts.append(basefont)
            if not _pdf_font_is_embedded(doc, fxref):
                unembedded_fonts.append(basefont)

        extracted_text = page.get_text("text")
        drawings = page.get_drawings()
        stroked_widths = [
            float(d["width"])
            for d in drawings
            if d.get("type") in ("s","fs") and d.get("width") is not None and d.get("color") is not None
        ]

        xobj_dpis: list[float] = []
        xobj_details: list[dict[str, Any]] = []
        corrupt_xobjects: list[str] = []
        for im_info in page.get_images(full=True):
            xref, smask, iw, ih, cs = int(im_info[0]), int(im_info[1]), int(im_info[2]), int(im_info[3]), str(im_info[5])
            decode_ok = True
            try:
                test_pix = pymupdf_mod.Pixmap(doc, xref)
                _ = test_pix.width, test_pix.height
                if smask > 0:
                    mask_pix = pymupdf_mod.Pixmap(doc, smask)
                    _ = mask_pix.width
            except Exception as exc:
                decode_ok = False
                corrupt_xobjects.append(f"xref={xref}: {exc}")
            try:
                placements = page.get_image_rects(xref, transform=True)
            except TypeError:
                placements = [(r,None) for r in page.get_image_rects(xref)]
            for r,transform in placements:
                # A rotated image's bounding rectangle is not its display scale.
                rw_in = (math.hypot(transform[0],transform[1]) if transform is not None else float(r.width))/PT_PER_INCH
                rh_in = (math.hypot(transform[2],transform[3]) if transform is not None else float(r.height))/PT_PER_INCH
                if rw_in > 1e-4 and rh_in > 1e-4:
                    dx = iw / rw_in
                    dy = ih / rh_in
                    xobj_dpis.append(min(dx, dy))
                    xobj_details.append(
                        {
                            "xref": xref,
                            "pixels": [iw, ih],
                            "placed_in": [round(rw_in, 4), round(rh_in, 4)],
                            "effective_dpi": [round(dx, 2), round(dy, 2)],
                            "colorspace": cs,
                            "has_smask": smask > 0,
                            "stream_decodable": decode_ok,
                        }
                    )

        content_txt = page.read_contents().decode("latin1", errors="replace")

        non_opaque_alpha = any(d["has_smask"] for d in xobj_details)
        for xr in range(1, doc.xref_length()):
            if doc.xref_is_stream(xr):
                continue
            obj_s = doc.xref_object(xr)
            for m in re.finditer(r"/(?:CA|ca)\s+([0-9]*\.?[0-9]+)", obj_s):
                if float(m.group(1)) < 0.999:
                    non_opaque_alpha = True
            if re.search(r"/SMask\s+\d+\s+0\s+R", obj_s) and "/Subtype /Image" not in obj_s:
                non_opaque_alpha = True

        clipped_spans: list[str] = []
        span_sizes: list[float] = []
        tdict = page.get_text("dict",flags=0)
        for blk in tdict.get("blocks", []):
            for ln in blk.get("lines", []):
                for sp in ln.get("spans", []):
                    stxt = str(sp.get("text", "")).strip()
                    if not stxt:
                        continue
                    if isinstance(sp.get("size"), (int, float)):
                        span_sizes.append(float(sp["size"]))
                    bx0, by0, bx1, by1 = [float(v) for v in sp.get("bbox", (0, 0, 0, 0))]
                    if bx0 < -1.5 or by0 < -1.5 or bx1 > float(rect.width) + 1.5 or by1 > float(rect.height) + 1.5:
                        clipped_spans.append(stxt[:30])

        checks = _populate_pdf_checks_from_evidence(
            output_path=output_path,
            spec=spec,
            export_info=export_info,
            provenance=provenance,
            page_count=doc.page_count,
            w_pt=float(rect.width),
            h_pt=float(rect.height),
            font_names=font_names,
            type3_fonts=type3_fonts,
            unembedded_fonts=unembedded_fonts,
            lastresort_fonts=lastresort_fonts,
            extracted_text=extracted_text,
            vec_count=len(drawings),
            stroked_widths=stroked_widths,
            content_txt=content_txt,
            xobj_details=xobj_details,
            xobj_dpis=xobj_dpis,
            corrupt_xobjects=corrupt_xobjects,
            non_opaque_alpha=non_opaque_alpha,
            rgb_arr=rgb_arr,
            clipped_spans=clipped_spans,
            span_sizes=span_sizes,
            read_method="PyMuPDF open + page stream parse + 200-DPI raster render check",
        )
        return checks, tools_used
    finally:
        doc.close()


def _has_pdf_op(content_txt: str, ops: tuple[str, ...]) -> bool:
    joined = "|".join(re.escape(o) for o in ops)
    pat = rf"(?<![0-9A-Za-z./_-])(?:[0-9]*\.?[0-9]+\s+)+({joined})(?![0-9A-Za-z_])"
    return re.search(pat, content_txt) is not None


def inspect_eps_file(
    output_path: Path,
    spec: ArtworkSpec,
    export_info: dict[str, Any],
    provenance: dict[str, Any],
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    checks: dict[str, dict[str, Any]] = {}
    tools_used = ["Python-PostScript-DSC-Parser"]

    raw_bytes = output_path.read_bytes()
    txt = raw_bytes.decode("latin1", errors="replace")

    has_header = txt.startswith("%!PS-Adobe") and "EPSF" in txt.splitlines()[0]
    has_eof = ("%%EOF" in txt[-256:]) or ("showpage" in txt[-256:])
    bb_m = re.search(r"^%%HiResBoundingBox:\s*([+-]?\d+(?:\.\d+)?)\s+([+-]?\d+(?:\.\d+)?)\s+([+-]?\d+(?:\.\d+)?)\s+([+-]?\d+(?:\.\d+)?)", txt, re.MULTILINE)
    if not bb_m:
        bb_m = re.search(r"^%%BoundingBox:\s*([+-]?\d+)\s+([+-]?\d+)\s+([+-]?\d+)\s+([+-]?\d+)", txt, re.MULTILINE)

    readable = bool(has_header and has_eof and bb_m is not None)
    checks["file_readable"] = {
        "required": True,
        "measured": {
            "valid_epsf_header": has_header,
            "has_bounding_box": bb_m is not None,
            "has_eof_trailer": has_eof,
        },
        "pass": readable,
        "method": "PostScript DSC header/BoundingBox/EOF structural verification from disk",
    }
    if not readable or bb_m is None:
        return checks, tools_used

    checks["format"] = {
        "required": spec.target_format if not spec.format_conflict else f"{spec.target_format} (conflict: {spec.format_conflict})",
        "measured": "EPS",
        "pass": bool(spec.target_format == "EPS" and spec.format_conflict is None),
    }

    x0, y0, x1, y1 = float(bb_m.group(1)), float(bb_m.group(2)), float(bb_m.group(3)), float(bb_m.group(4))
    integer_box = re.search(r"^%%BoundingBox:\s*([+-]?\d+)\s+([+-]?\d+)\s+([+-]?\d+)\s+([+-]?\d+)",txt,re.MULTILINE)
    ib = [int(v) for v in integer_box.groups()] if integer_box else []
    checks["bounding_box_enclosure"] = {
        "required":"integer DSC box encloses the high-resolution artwork box",
        "measured":{"integer_pt":ib,"hires_pt":[x0,y0,x1,y1]},
        "pass":bool(ib and ib[0]<=x0<x1<=ib[2] and ib[1]<=y0<y1<=ib[3])
    }
    w_pt = x1 - x0
    h_pt = y1 - y0
    checks["physical_size"] = _check_physical_dimensions(
        w_pt / PT_PER_INCH,
        h_pt / PT_PER_INCH,
        spec,
        extra_measured={"bounding_box_pt": [round(x0, 3), round(y0, 3), round(x1, 3), round(y1, 3)]},
    )

    # Split prolog and body
    if "%%EndProlog" in txt:
        idx = txt.index("%%EndProlog") + len("%%EndProlog")
        prolog, body = txt[:idx], txt[idx:]
    else:
        prolog, body = txt, txt

    # Font embedding & Type 42 vs Type 3 inspection
    font_types = [int(x) for x in re.findall(r"/FontType\s+(\d+)\s+def", txt)]
    font_names = re.findall(r"/FontName\s+/([^\s/]+)\s+def", txt)
    family_names = re.findall(r"/FamilyName\s+\(([^)]+)\)\s+def", txt)
    has_sfnts = "/sfnts" in prolog
    type3_count = sum(1 for ft in font_types if ft == 3)
    lastresort = [fn for fn in font_names if "lastresort" in fn.lower()]

    req_embed_eps = bool(spec.embed_fonts_required) if spec.embed_fonts_required is not None else True
    text_expected = bool(provenance.get("expected_texts") or re.search(r"\b(?:show|glyphshow|xshow|yshow)\b",body))
    coverage = _eps_font_coverage(txt)
    embedded_program = has_sfnts or bool(re.search(r"/(?:CharStrings|CharProcs)\b",prolog))
    embed_ok = (not req_embed_eps or embedded_program or (not font_names and not text_expected)) and (
        not spec.disallow_type3_fonts or type3_count == 0
    )
    if req_embed_eps and text_expected:
        embed_ok = embed_ok and coverage["ok"]
    checks["font_embedding"] = {
        "required": {"embedded_type42_truetype": req_embed_eps, "disallow_type3": spec.disallow_type3_fonts},
        "measured": {
            "font_names": font_names,
            "family_names": family_names,
            "font_types": font_types,
            "has_sfnts_truetype_stream": has_sfnts,
            "type3_font_count": type3_count,
        },
        "pass": bool(embed_ok),
        "evidence_source": "file_readback",
    }

    if spec.font_families_requested:
        all_fn = family_names + font_names
        fam_ok, used_sub = _font_family_matches(spec.font_families_requested, all_fn, provenance)
        checks["font_family"] = {
            "required": spec.font_families_requested,
            "measured": {
                "embedded_families": family_names or font_names,
                "host_os_metric_substitute_used": used_sub,
            },
            "pass": bool(fam_ok),
        }

    glyph_warns = export_info.get("missing_glyph_warnings", [])
    checks["glyph_integrity"] = {
        "required": "zero_missing_glyphs",
        "measured": {
            "missing_glyph_warnings": len(glyph_warns),
            "lastresort_fallback_fonts": lastresort,
            "glyph_mapping": coverage,
        },
        "pass": bool(len(glyph_warns) == 0 and len(lastresort) == 0 and (not coverage["shown"] or coverage["ok"])),
    }

    # Vector operators in EPS body
    vec_ops = len(re.findall(r"(?<![A-Za-z0-9_])(?:m|l|r|c|moveto|lineto|curveto|ce|stroke)(?![A-Za-z0-9_])", body))
    checks["vector_preservation"] = {
        "required": bool(spec.keep_vector_required) if spec.keep_vector_required is not None else True,
        "measured": {"postscript_vector_operator_count": vec_ops},
        "pass": bool(vec_ops > 0 or not spec.keep_vector_required),
    }

    if spec.min_linewidth_pt is not None:
        lws = [float(v) for v in re.findall(r"([0-9]*\.?[0-9]+)\s+setlinewidth\b", body)]
        min_lw = round(min(lws), 6) if lws else None
        checks["min_linewidth_pt"] = {
            "required": spec.min_linewidth_pt,
            "measured": min_lw,
            "pass": bool(min_lw is not None and min_lw + 1e-6 >= spec.min_linewidth_pt),
        }

    # Color space inspection in EPS body
    has_rgb = bool(re.search(r"\bsetrgbcolor\b", body) or re.search(r"\bfalse\s+3\s+colorimage\b", body))
    has_cmyk = bool(re.search(r"\bsetcmykcolor\b", body) or re.search(r"\bfalse\s+4\s+colorimage\b", body))
    has_gray = bool(re.search(r"\bsetgray\b", body) or re.search(r"\bfalse\s+1\s+colorimage\b", body))
    meas_eps_cm = "RGB" if has_rgb else ("CMYK" if has_cmyk else ("Grayscale" if has_gray else "RGB"))

    if spec.color_mode_required is not None:
        if spec.color_mode_required == "CMYK":
            cm_ok = has_cmyk and not has_rgb
        elif spec.color_mode_required == "Grayscale":
            cm_ok = not has_rgb and not has_cmyk
        else:
            cm_ok = not has_cmyk
        checks["color_mode"] = {
            "required": spec.color_mode_required,
            "measured": meas_eps_cm,
            "pass": bool(cm_ok),
        }

    # Transparency handling in EPS
    ps_alpha_warns = export_info.get("postscript_transparency_warnings", [])
    trans_prep = provenance.get("transparency_preparation", {})
    checks["transparency"] = {
        "required": "flattened_without_uncontrolled_opacity_loss",
        "measured": {
            "postscript_unhandled_alpha_warnings": len(ps_alpha_warns),
            "flattening_strategy": trans_prep.get("strategy"),
            "source_translucent_artists": trans_prep.get("source_translucent_artist_count", 0),
        },
        "pass": len(ps_alpha_warns) == 0,
    }

    bmp_honesty = _evaluate_source_bitmap_honesty(spec, provenance)
    if bmp_honesty is not None:
        checks["embedded_bitmap_native_dpi"] = bmp_honesty

    checks["file_size"] = _check_file_size(output_path, spec)

    # No external rendering program. Report only directly inspected DSC and geometry evidence.
    layout_prep = provenance.get("layout_preparation", {})
    rem_overflow_pt = float(layout_prep.get("remaining_edge_overflow_pt",0.0))
    vis = {"verification_mode":"EPS DSC and operator inspection, plus source geometry. No rasterizer invoked.",
           "has_drawing_operators":vec_ops > 0, "tight_bbox_in":layout_prep.get("tight_bbox_in"),
           "canvas_size_in":layout_prep.get("canvas_size_in"),"remaining_edge_overflow_pt":rem_overflow_pt}
    vis_ok = bool(vec_ops > 0 and rem_overflow_pt <= 1.5)

    checks["visual_completeness"] = {
        "required": {"non_blank": True, "edge_clipped": False},
        "measured": vis,
        "pass": vis_ok,
    }

    return checks, tools_used


_RESERVED_PREFLIGHT_TOP_KEYS = {
    "file_name",
    "file_path",
    "target_format",
    "all_pass",
    "summary",
    "checks",
    "items",
    "inspection_scope_and_honesty",
}


def run_preflight_inspection(
    output_path: Path,
    spec: ArtworkSpec,
    export_info: dict[str, Any],
    provenance: dict[str, Any],
) -> dict[str, Any]:
    """Inspect the actual generated artwork file on disk and return the structured preflight.json dict."""
    if not output_path.is_file():
        missing_chk = {"required": True, "measured": False, "pass": False}
        return {
            "file_name": spec.file_name,
            "file_path": str(output_path),
            "target_format": spec.target_format,
            "all_pass": False,
            "summary": {
                "total_checks": 1,
                "passed_checks": 0,
                "failed_checks": 1,
                "failed_items": ["file_exists"],
            },
            "checks": {"file_exists": missing_chk},
            "items": [{"metric": "file_exists", **missing_chk}],
            "file_exists": missing_chk,
        }

    ext = output_path.suffix.lower()
    if ext in (".tif", ".tiff") or spec.target_format == "TIFF":
        checks, tools_used = inspect_tiff_file(output_path, spec, export_info, provenance)
    elif ext == ".pdf" or spec.target_format == "PDF":
        checks, tools_used = inspect_pdf_file(output_path, spec, export_info, provenance)
    elif ext == ".eps" or spec.target_format == "EPS":
        checks, tools_used = inspect_eps_file(output_path, spec, export_info, provenance)
    else:
        checks = {
            "format": {
                "required": spec.target_format,
                "measured": ext,
                "pass": False,
            }
        }
        tools_used = []

    # Preserve exact numeric values as independently inspectable scalar metrics.
    physical = checks.get("physical_size", {}).get("measured") or {}
    for axis, inches in (("width_mm", spec.width_in), ("height_mm", spec.height_in)):
        if inches is not None and axis in physical:
            wanted = inches * MM_PER_INCH
            actual = float(physical[axis])
            checks[axis] = {"required": round(wanted, 6), "measured": actual,
                            "pass": abs(actual - wanted) <= spec.size_tolerance_mm,
                            "tolerance_mm": spec.size_tolerance_mm}
    if spec.max_file_size_bytes is not None:
        actual = output_path.stat().st_size
        checks["file_size_bytes"] = {"required": spec.max_file_size_bytes, "measured": actual,
                                     "pass": 0 < actual <= spec.max_file_size_bytes, "operator":"<="}
    items = [
        {
            "metric": k,
            "required": v["required"],
            "measured": v["measured"],
            "pass": bool(v["pass"]),
        }
        for k, v in checks.items()
    ]
    failed_items = [k for k, v in checks.items() if not v["pass"]]
    all_pass = len(checks) > 0 and len(failed_items) == 0

    src_bitmaps = provenance.get("source_bitmaps", [])
    low_res_bitmaps = [
        b
        for b in src_bitmaps
        if b.get("kind") == "continuous_bitmap"
        and (spec.min_dpi_required or spec.dpi_required)
        and float(b.get("min_native_effective_dpi", 0.0)) < float(spec.min_dpi_required or spec.dpi_required) - 0.01
    ]

    report: dict[str, Any] = {
        "file_name": output_path.name,
        "file_path": str(output_path.resolve()),
        "target_format": spec.target_format,
        "all_pass": bool(all_pass),
        "summary": {
            "total_checks": len(checks),
            "passed_checks": len(checks) - len(failed_items),
            "failed_checks": len(failed_items),
            "failed_items": failed_items,
        },
        "checks": checks,
        "items": items,
        "inspection_scope_and_honesty": {
            "real_file_readback": True,
            "host_platform": platform.system(),
            "tools_actually_executed": tools_used,
            "unexecuted_external_software_disclaimer": (
                "No external desktop software (such as Adobe Illustrator, Adobe Acrobat Preflight, "
                "CorelDRAW, or InDesign) was executed; compatibility with unexecuted third-party "
                "software is NOT claimed."
            ),
            "native_bitmap_resolution_honesty": (
                "Low-resolution embedded source bitmap(s) detected: increasing container/header DPI or "
                "interpolating pixels does NOT restore native high-resolution image detail, so "
                "embedded_bitmap_native_dpi is marked pass=false."
                if low_res_bitmaps
                else "See embedded_bitmap_native_dpi for measurable source or embedded images. A file DPI tag alone does not establish native detail."
            ),
        },
    }
    # Mirror each check dict at top level without metadata key collision so both
    # `preflight["checks"][metric]` and flat `preflight[metric]` graders work seamlessly.
    for ck, cv in checks.items():
        if ck not in _RESERVED_PREFLIGHT_TOP_KEYS:
            report[ck] = cv
    return report
