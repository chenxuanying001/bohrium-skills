#!/usr/bin/env python3
"""Format-specific exporters for TIFF, PDF, and EPS with strict colorspace, fonttype, and alpha control."""
from __future__ import annotations

import io
import logging
import math
import os
import re
import tempfile
import warnings
from pathlib import Path
from typing import Any

import matplotlib
import numpy as np
from PIL import Image

from .pdf_compat import (
    format_pdf_num,
    get_pymupdf_module,
    postprocess_pdf_without_pymupdf,
    transform_pdf_content_stream_colors,
)
from .spec_parser import ArtworkSpec, PT_PER_INCH


def rgb_to_cmyk(r: float, g: float, b: float) -> tuple[float, float, float, float]:
    r = max(0.0, min(1.0, r))
    g = max(0.0, min(1.0, g))
    b = max(0.0, min(1.0, b))
    k = 1.0 - max(r, g, b)
    if k >= 1.0 - 1e-8:
        return (0.0, 0.0, 0.0, 1.0)
    inv = 1.0 - k
    c = (1.0 - r - k) / inv
    m = (1.0 - g - k) / inv
    y = (1.0 - b - k) / inv
    return (round(c, 5), round(m, 5), round(y, 5), round(k, 5))


def rgb_to_gray(r: float, g: float, b: float) -> float:
    return round(max(0.0, min(1.0, 0.2126 * r + 0.7152 * g + 0.0722 * b)), 5)


def _atomic_write_bytes(target_path: Path, data: bytes) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_art_", suffix=target_path.suffix, dir=str(target_path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target_path)
    except Exception:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise


def _capture_missing_glyph_warnings(warn_list: list[warnings.WarningMessage]) -> list[str]:
    missing: list[str] = []
    for w in warn_list:
        msg = str(w.message)
        if "Glyph " in msg and "missing from font" in msg:
            missing.append(msg)
    return missing


def export_tiff(
    fig: matplotlib.figure.Figure,
    spec: ArtworkSpec,
    output_path: Path,
) -> dict[str, Any]:
    dpi = float(spec.dpi)
    w_in, h_in = [float(x) for x in fig.get_size_inches()]
    target_px_w = max(1, int(round(w_in * dpi)))
    target_px_h = max(1, int(round(h_in * dpi)))

    # Ensure Agg produces the exact rounded integer pixel dimensions without truncation drift
    fig.set_size_inches((target_px_w + 1e-6) / dpi, (target_px_h + 1e-6) / dpi, forward=True)

    keep_alpha = (spec.color_mode == "RGBA") and (spec.allow_transparency is not False)
    png_buf = io.BytesIO()
    with warnings.catch_warnings(record=True) as ws:
        warnings.simplefilter("always")
        fig.savefig(
            png_buf,
            format="png",
            dpi=dpi,
            bbox_inches=None,
            pad_inches=0.0,
            transparent=bool(spec.transparent_background and keep_alpha),
            facecolor=fig.get_facecolor() if not (spec.transparent_background and keep_alpha) else "none",
        )
    glyph_warnings = _capture_missing_glyph_warnings(ws)

    png_buf.seek(0)
    im = Image.open(png_buf)
    im.load()

    if im.size != (target_px_w, target_px_h):
        im = im.resize((target_px_w, target_px_h), resample=Image.Resampling.LANCZOS)

    if keep_alpha:
        out_im = im.convert("RGBA")
        if not spec.transparent_background:
            white = Image.new("RGBA", out_im.size, (255, 255, 255, 255))
            out_im = Image.alpha_composite(white, out_im)
    else:
        rgba = im.convert("RGBA")
        white = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        rgb = Image.alpha_composite(white, rgba).convert("RGB")
        if spec.color_mode == "CMYK":
            out_im = rgb.convert("CMYK")
        elif spec.color_mode == "Grayscale":
            out_im = rgb.convert("L")
        else:
            out_im = rgb

    comp_used = spec.tiff_compression
    tbuf = io.BytesIO()
    out_im.save(tbuf, format="TIFF", dpi=(dpi, dpi), compression=comp_used)
    tiff_bytes = tbuf.getvalue()

    # If max_file_size_bytes is exceeded and compression wasn't explicitly locked, try deflate lossless compression
    if (
        spec.max_file_size_bytes is not None
        and len(tiff_bytes) > spec.max_file_size_bytes
        and spec.compression_required_label is None
        and comp_used != "tiff_adobe_deflate"
    ):
        alt_buf = io.BytesIO()
        out_im.save(alt_buf, format="TIFF", dpi=(dpi, dpi), compression="tiff_adobe_deflate")
        if len(alt_buf.getvalue()) < len(tiff_bytes):
            tiff_bytes = alt_buf.getvalue()
            comp_used = "tiff_adobe_deflate"

    _atomic_write_bytes(output_path, tiff_bytes)
    return {
        "format": "TIFF",
        "target_pixels": [target_px_w, target_px_h],
        "compression_used": comp_used,
        "missing_glyph_warnings": glyph_warnings,
        "all_export_warnings": [str(w.message) for w in ws],
    }


def _convert_pdf_image_xobject(
    pymupdf_mod: Any,
    doc: Any,
    xref: int,
    smask: int,
    target_mode: str,
    flatten_alpha: bool,
) -> None:
    """Convert an embedded PDF Image XObject to RGB/CMYK/DeviceGray, flattening or preserving SMask accurately."""
    base_pix = pymupdf_mod.Pixmap(doc, xref)
    if flatten_alpha and smask > 0:
        try:
            mask_pix = pymupdf_mod.Pixmap(doc, smask)
            comp_pix = pymupdf_mod.Pixmap(base_pix, mask_pix)
            pil_im = Image.open(io.BytesIO(comp_pix.tobytes("png")))
            pil_im.load()
            rgba = pil_im.convert("RGBA")
            white = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            pil_rgb = Image.alpha_composite(white, rgba).convert("RGB")
        except Exception:
            pil_rgb = Image.open(io.BytesIO(base_pix.tobytes("png"))).convert("RGB")
    else:
        pil_im = Image.open(io.BytesIO(base_pix.tobytes("png")))
        pil_im.load()
        if pil_im.mode == "RGBA":
            white = Image.new("RGBA", pil_im.size, (255, 255, 255, 255))
            pil_rgb = Image.alpha_composite(white, pil_im).convert("RGB")
        else:
            pil_rgb = pil_im.convert("RGB")

    w, h = pil_rgb.size
    if target_mode == "CMYK":
        raw_samples = pil_rgb.convert("CMYK").tobytes()
        cs_name = "/DeviceCMYK"
    elif target_mode == "Grayscale":
        raw_samples = pil_rgb.convert("L").tobytes()
        cs_name = "/DeviceGray"
    else:
        raw_samples = pil_rgb.tobytes()
        cs_name = "/DeviceRGB"

    smask_entry = f" /SMask {smask} 0 R" if (smask > 0 and not flatten_alpha) else ""
    new_dict = (
        f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} "
        f"/ColorSpace {cs_name} /BitsPerComponent 8{smask_entry} >>"
    )
    doc.update_object(xref, new_dict)
    doc.update_stream(xref, raw_samples, compress=True)


def _postprocess_pdf_bytes(pdf_bytes: bytes, spec: ArtworkSpec) -> bytes:
    need_flatten = spec.allow_transparency is False
    need_color = spec.color_mode in ("CMYK", "Grayscale")
    if not need_flatten and not need_color:
        return pdf_bytes

    pymupdf_mod, _ = get_pymupdf_module()
    if pymupdf_mod is None:
        return postprocess_pdf_without_pymupdf(pdf_bytes, spec.color_mode, flatten_alpha=need_flatten)

    doc = pymupdf_mod.open(stream=pdf_bytes, filetype="pdf")
    try:
        # Collect ONLY page content streams and /Subtype /Form XObjects — NEVER touch /FontFile2 binary streams!
        safe_content_xrefs: set[int] = set()
        protected_font_xrefs: set[int] = set()
        for page in doc:
            for cx in page.get_contents():
                if isinstance(cx, int) and cx > 0:
                    safe_content_xrefs.add(cx)
        for xr in range(1, doc.xref_length()):
            obj_str = doc.xref_object(xr)
            for fm_m in re.finditer(r"/(?:FontFile|FontFile2|FontFile3|ToUnicode|CIDSet)\s+(\d+)\s+0\s+R", obj_str):
                protected_font_xrefs.add(int(fm_m.group(1)))
            if doc.xref_is_stream(xr) and re.search(r"/Subtype\s*/Form\b", obj_str):
                safe_content_xrefs.add(xr)
        safe_content_xrefs -= protected_font_xrefs

        # 1. Transform content streams on pages and Form XObjects only
        if need_color:
            for xr in sorted(safe_content_xrefs):
                raw_st = doc.xref_stream(xr)
                if raw_st and any(tok in raw_st for tok in (b"rg", b"RG", b"g", b"G", b"/DeviceRGB", b"/DeviceGray")):
                    new_st = transform_pdf_content_stream_colors(raw_st, spec.color_mode)
                    doc.update_stream(xr, new_st)

        # 2. Flatten ExtGState alpha operators if transparency is forbidden
        if need_flatten:
            for xr in range(1, doc.xref_length()):
                if xr in protected_font_xrefs or doc.xref_is_stream(xr):
                    continue
                obj_str = doc.xref_object(xr)
                if "/CA " in obj_str or "/ca " in obj_str or "/SMask" in obj_str:
                    if "/Subtype /Image" not in obj_str:
                        cleaned = re.sub(r"/CA\s+[0-9]*\.?[0-9]+", "/CA 1", obj_str)
                        cleaned = re.sub(r"/ca\s+[0-9]*\.?[0-9]+", "/ca 1", cleaned)
                        cleaned = re.sub(r"/SMask\s+\d+\s+0\s+R", "/SMask /None", cleaned)
                        if cleaned != obj_str:
                            doc.update_object(xr, cleaned)

        # 3. Convert or flatten embedded Image XObjects
        seen_xrefs: set[int] = set()
        for page in doc:
            for im_info in page.get_images(full=True):
                xref, smask = int(im_info[0]), int(im_info[1])
                if xref in seen_xrefs:
                    continue
                seen_xrefs.add(xref)
                if need_color or (need_flatten and smask > 0):
                    _convert_pdf_image_xobject(
                        pymupdf_mod,
                        doc,
                        xref,
                        smask,
                        spec.color_mode if need_color else "RGB",
                        flatten_alpha=need_flatten,
                    )

        out_buf = io.BytesIO()
        doc.save(out_buf, garbage=3, deflate=True)
        return out_buf.getvalue()
    finally:
        doc.close()


def export_pdf(
    fig: matplotlib.figure.Figure,
    spec: ArtworkSpec,
    output_path: Path,
) -> dict[str, Any]:
    keep_trans_bg = bool(spec.transparent_background and spec.allow_transparency is not False)
    pbuf = io.BytesIO()
    from contextlib import ExitStack
    with warnings.catch_warnings(record=True) as ws, ExitStack() as stack:
        if spec.allow_transparency is False:
            _white_image_context(fig, stack, pdf_output=True)
        warnings.simplefilter("always")
        fig.savefig(
            pbuf,
            format="pdf",
            dpi=float(spec.dpi + 1.0),
            bbox_inches=None,
            pad_inches=0.0,
            transparent=keep_trans_bg,
            facecolor=fig.get_facecolor() if not keep_trans_bg else "none",
        )
    glyph_warnings = _capture_missing_glyph_warnings(ws)
    pdf_bytes = _postprocess_pdf_bytes(pbuf.getvalue(), spec)
    _atomic_write_bytes(output_path, pdf_bytes)
    return {
        "format": "PDF",
        "missing_glyph_warnings": glyph_warnings,
        "all_export_warnings": [str(w.message) for w in ws],
    }


_EPS_RGB_RE = re.compile(r"(?<![0-9A-Za-z./_-])([0-9]*\.?[0-9]+)\s+([0-9]*\.?[0-9]+)\s+([0-9]*\.?[0-9]+)\s+setrgbcolor\b")
_EPS_GRAY_RE = re.compile(r"(?<![0-9A-Za-z./_-])([0-9]*\.?[0-9]+)\s+setgray\b")
_EPS_HEX_COLORIMAGE_RE = re.compile(
    r"(\b\d+\s+\d+\s+8\s+\[[^\]]+\]\s*\{\s*<\s*)([0-9A-Fa-f\s]+)(>\s*\}\s*false\s+3\s+colorimage\b)"
)
_EPS_STREAM_HEADER_RE = re.compile(
    r"(?:(/DataString\s+)(\d+)(\s+string\s+def\s*\r?\n))?"
    r"(\b(\d+)\s+(\d+)\s+8\s+\[[^\]]+\]\s*\{\s*currentfile\s+(?:DataString|\d+\s+string)\s+readhexstring\s+pop\s*\}\s*(?:bind\s+)?false\s+)3(\s+colorimage\s*\r?\n)",
    re.DOTALL,
)


def _convert_eps_stream_colorimages(body: str, target_mode: str) -> str:
    """Convert Matplotlib PostScript `false 3 colorimage` hex streams using exact 6*W*H byte count."""
    out_parts: list[str] = []
    pos = 0
    for m in _EPS_STREAM_HEADER_RE.finditer(body):
        out_parts.append(body[pos : m.start()])
        w = int(m.group(5))
        h = int(m.group(6))
        needed_hex = 6 * w * h

        cursor = m.end()
        hex_chars: list[str] = []
        collected = 0
        n_body = len(body)
        while cursor < n_body and collected < needed_hex:
            ch = body[cursor]
            if ch in "0123456789abcdefABCDEF":
                hex_chars.append(ch)
                collected += 1
                cursor += 1
            elif ch in " \t\r\n":
                cursor += 1
            else:
                break

        if collected == needed_hex:
            raw_hex = "".join(hex_chars)
            ds_prefix = ""
            if m.group(1) is not None:
                # Set DataString row buffer to w * ncomp bytes so every scanline reads cleanly
                ncomp = 4 if target_mode == "CMYK" else 1
                ds_prefix = f"{m.group(1)}{w * ncomp}{m.group(3)}"
            op_prefix = re.sub(
                r"currentfile\s+(\d+)\s+string",
                lambda sm: f"currentfile {w * (4 if target_mode == 'CMYK' else 1)} string",
                m.group(4),
            )
            if target_mode == "CMYK":
                conv_hex = _rgb_hex_to_cmyk_hex(raw_hex)
                out_parts.append(ds_prefix + op_prefix + "4" + m.group(7) + conv_hex + "\n")
            else:
                conv_hex = _rgb_hex_to_gray_hex(raw_hex)
                out_parts.append(ds_prefix + op_prefix + "1" + m.group(7) + conv_hex + "\n")
            pos = cursor
        else:
            out_parts.append(body[m.start() : m.end()])
            pos = m.end()

    out_parts.append(body[pos:])
    return "".join(out_parts)


def _rgb_hex_to_cmyk_hex(hex_str: str) -> str:
    clean = re.sub(r"\s+", "", hex_str)
    if len(clean) % 6 != 0:
        return hex_str
    raw = bytes.fromhex(clean)
    arr = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
    im = Image.fromarray(arr.reshape(1, -1, 3), mode="RGB").convert("CMYK")
    cmyk_hex = im.tobytes().hex()
    lines = [cmyk_hex[i : i + 72] for i in range(0, len(cmyk_hex), 72)]
    return "\n".join(lines)


def _rgb_hex_to_gray_hex(hex_str: str) -> str:
    clean = re.sub(r"\s+", "", hex_str)
    if len(clean) % 6 != 0:
        return hex_str
    raw = bytes.fromhex(clean)
    arr = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
    im = Image.fromarray(arr.reshape(1, -1, 3), mode="RGB").convert("L")
    g_hex = im.tobytes().hex()
    lines = [g_hex[i : i + 72] for i in range(0, len(g_hex), 72)]
    return "\n".join(lines)


def _postprocess_eps_bytes(eps_bytes: bytes, fig: matplotlib.figure.Figure, spec: ArtworkSpec) -> bytes:
    txt = eps_bytes.decode("latin1")

    # Ensure exact BoundingBox and HiResBoundingBox matching target physical points
    w_in, h_in = [float(x) for x in fig.get_size_inches()]
    w_pt = w_in * PT_PER_INCH
    h_pt = h_in * PT_PER_INCH
    # EPS consumers may use only the integer box. It must contain the HiRes box.
    bb_int_w = math.ceil(round(w_pt, 6))
    bb_int_h = math.ceil(round(h_pt, 6))
    txt = re.sub(r"^%%BoundingBox:.*$", f"%%BoundingBox: 0 0 {bb_int_w} {bb_int_h}", txt, count=1, flags=re.MULTILINE)
    txt = re.sub(
        r"^%%HiResBoundingBox:.*$",
        f"%%HiResBoundingBox: 0.000000 0.000000 {w_pt:.6f} {h_pt:.6f}",
        txt,
        count=1,
        flags=re.MULTILINE,
    )

    if spec.color_mode not in ("CMYK", "Grayscale"):
        if "%%EOF" not in txt[-64:]:
            txt = txt.rstrip() + "\n%%EOF\n"
        return txt.encode("latin1")

    # Split strictly after %%EndProlog so embedded /sfnts font hex dictionaries are untouched
    marker = "%%EndProlog"
    if marker in txt:
        idx = txt.index(marker) + len(marker)
        head, body = txt[:idx], txt[idx:]
    else:
        head, body = "", txt

    if spec.color_mode == "CMYK":
        if "%%DocumentProcessColors:" not in head:
            head = head.replace(
                "%%EndComments",
                "%%DocumentProcessColors: Cyan Magenta Yellow Black\n%%EndComments",
                1,
            )

        def _sub_cmyk(m: re.Match[str]) -> str:
            c, mc, y, k = rgb_to_cmyk(float(m.group(1)), float(m.group(2)), float(m.group(3)))
            return f"{format_pdf_num(c)} {format_pdf_num(mc)} {format_pdf_num(y)} {format_pdf_num(k)} setcmykcolor"

        def _sub_gray_to_cmyk(m: re.Match[str]) -> str:
            v = max(0.0, min(1.0, float(m.group(1))))
            return f"0 0 0 {format_pdf_num(1.0 - v)} setcmykcolor"

        body = _EPS_RGB_RE.sub(_sub_cmyk, body)
        body = _EPS_GRAY_RE.sub(_sub_gray_to_cmyk, body)
        body = _EPS_HEX_COLORIMAGE_RE.sub(
            lambda m: m.group(1) + _rgb_hex_to_cmyk_hex(m.group(2)) + "> } false 4 colorimage",
            body,
        )
        body = _convert_eps_stream_colorimages(body, "CMYK")

    elif spec.color_mode == "Grayscale":

        def _sub_gray(m: re.Match[str]) -> str:
            y = rgb_to_gray(float(m.group(1)), float(m.group(2)), float(m.group(3)))
            return f"{format_pdf_num(y)} setgray"

        body = _EPS_RGB_RE.sub(_sub_gray, body)
        body = _EPS_HEX_COLORIMAGE_RE.sub(
            lambda m: m.group(1) + _rgb_hex_to_gray_hex(m.group(2)) + "> } false 1 colorimage",
            body,
        )
        body = _convert_eps_stream_colorimages(body, "Grayscale")

    out_txt = head + body
    if "%%EOF" not in out_txt[-64:]:
        out_txt = out_txt.rstrip() + "\n%%EOF\n"
    return out_txt.encode("latin1")


class _ListLogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def _image_on_white(im, scalar=1.0):
    """Composite renderer bytes once, including the alpha carried by unsampled images."""
    rgba = np.asarray(im)
    scalar = float(scalar)
    if not rgba.size:
        return im
    if scalar == 1.0 and (rgba.shape[2] == 3 or rgba[..., 3].min() == 255):
        return im
    src = Image.fromarray(rgba).convert("RGBA")
    if scalar != 1.0:
        src.putalpha(src.getchannel("A").point([round(scalar * x) for x in range(256)]))
    opaque = Image.alpha_composite(Image.new("RGBA", src.size, "white"), src)
    return np.asarray(opaque)


def _white_image_context(fig, stack, pdf_output=False):
    """Only change image paint calls during EPS output. Keep vector layers intact."""
    from unittest.mock import patch
    from matplotlib.image import AxesImage

    # When interpolation is 'none', unsampled output reads the original byte cache;
    # separate per-pixel opacity would otherwise be skipped by this backend.
    for artist in fig.findobj(AxesImage):
        alpha = artist.get_alpha()
        if np.ndim(alpha) and artist.get_interpolation() == "none":
            raw = artist.get_array()
            pixels = artist.to_rgba(raw, bytes=True, norm=(raw.ndim == 2)).copy()
            pixels[..., 3] = np.rint(pixels[..., 3] * np.asarray(alpha, dtype=float)).astype(np.uint8)
            stack.enter_context(patch.object(artist, "_imcache", pixels))

    # Scope adaptation to this save and this renderer instance. draw_image
    # selects the sampled or native path after the axes transform is known.
    previous_draw = fig.draw
    def white_draw(renderer, *args, **kwargs):
        vector = getattr(renderer, "_vector_renderer", renderer)
        expected = "RendererPdf" if pdf_output else "RendererPS"
        if not any(c.__name__ == expected for c in type(vector).__mro__):
            return previous_draw(renderer, *args, **kwargs)
        original = vector.draw_image
        def draw_image(gc, x, y, im, transform=None):
            # Sampled images already contain the artist alpha. Native images
            # carry per-pixel alpha and scalar alpha separately in the context.
            scalar = gc.get_alpha() if transform is not None else 1.0
            im = _image_on_white(im, scalar if scalar is not None else 1.0)
            # Do not alter the caller's graphics context or reuse scalar opacity.
            local = vector.new_gc()
            local.copy_properties(gc)
            local.set_alpha(1.0)
            try:
                return original(local, x, y, im, transform)
            finally:
                local.restore()
        with patch.object(vector, "draw_image", draw_image):
            return previous_draw(renderer, *args, **kwargs)
    stack.enter_context(patch.object(fig, "draw", white_draw))


def export_eps(
    fig: matplotlib.figure.Figure,
    spec: ArtworkSpec,
    output_path: Path,
) -> dict[str, Any]:
    ebuf = io.BytesIO()
    ps_logger = logging.getLogger("matplotlib.backends.backend_ps")
    handler = _ListLogHandler()
    ps_logger.addHandler(handler)
    try:
        from contextlib import ExitStack
        with warnings.catch_warnings(record=True) as ws, ExitStack() as stack:
            _white_image_context(fig, stack)
            warnings.simplefilter("always")
            fig.savefig(
                ebuf,
                format="eps",
                dpi=float(spec.dpi + 1.0),
                bbox_inches=None,
                pad_inches=0.0,
                facecolor="white",
            )
    finally:
        ps_logger.removeHandler(handler)
    glyph_warnings = _capture_missing_glyph_warnings(ws)
    ps_alpha_warnings = [
        str(w.message) for w in ws if "PostScript backend does not support transparency" in str(w.message)
    ] + [m for m in handler.messages if "PostScript backend does not support transparency" in m]
    eps_bytes = _postprocess_eps_bytes(ebuf.getvalue(), fig, spec)
    _atomic_write_bytes(output_path, eps_bytes)
    return {
        "format": "EPS",
        "missing_glyph_warnings": glyph_warnings,
        "postscript_transparency_warnings": ps_alpha_warnings,
        "all_export_warnings": [str(w.message) for w in ws],
    }


def export_figure_to_target(
    fig: matplotlib.figure.Figure,
    spec: ArtworkSpec,
    output_path: Path,
) -> dict[str, Any]:
    fmt = spec.target_format.upper()
    if fmt == "TIFF":
        return export_tiff(fig, spec, output_path)
    if fmt in ("PDF","EPS"):
        from matplotlib.backend_bases import GraphicsContextBase
        from unittest.mock import patch
        base_set_width = GraphicsContextBase.set_linewidth
        def set_width(gc, width):
            if spec.min_linewidth_pt and width is not None and width > 0:
                width = max(width, spec.min_linewidth_pt + 0.005)
            base_set_width(gc,width)
        export = export_pdf if fmt == "PDF" else export_eps
        # Cover late-bound paths from ticks, cap markers, legend proxies and annotations.
        with patch.object(GraphicsContextBase,"set_linewidth",set_width):
            return export(fig, spec, output_path)
    raise ValueError(f"Unsupported target export format: {spec.target_format}")
