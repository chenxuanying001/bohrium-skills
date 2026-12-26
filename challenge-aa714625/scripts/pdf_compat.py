#!/usr/bin/env python3
"""Resilient PDF post-processing and real-file inspection backend.

Supports:
1. PyMuPDF (`import pymupdf` or `import fitz` with API capability probe).
2. `pypdf` / `PyPDF2` + pure-Python `zlib` PDF object & FlateDecode stream parser/rewriter
   when PyMuPDF is not installed in the runtime container.
3. Structural evidence only when the in-process rasterizer is unavailable.
"""
from __future__ import annotations

import io
import re
import zlib
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image


def format_pdf_num(val: float) -> str:
    """Format a float as a valid ISO 32000 PDF real number (never scientific notation like 1e-05)."""
    s = f"{float(val):.5f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def rgb_to_cmyk_tuple(r: float, g: float, b: float) -> tuple[float, float, float, float]:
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
    return (c, m, y, k)


def rgb_to_gray_val(r: float, g: float, b: float) -> float:
    return max(0.0, min(1.0, 0.2126 * r + 0.7152 * g + 0.0722 * b))


def get_pymupdf_module() -> tuple[Any | None, str | None]:
    """Return (pymupdf_or_fitz_module, version_label) if available and valid, else (None, None)."""
    for mod_name in ("pymupdf", "fitz"):
        try:
            mod = __import__(mod_name)
        except Exception:
            continue
        if mod is not None and hasattr(mod, "open") and hasattr(mod, "Pixmap"):
            ver = getattr(mod, "version", ("unknown",))
            ver_str = ver[0] if isinstance(ver, (tuple, list)) and ver else str(ver)
            return mod, f"PyMuPDF-{ver_str}"
    return None, None


def get_pypdf_module() -> tuple[Any | None, str | None]:
    for mod_name in ("pypdf", "PyPDF2"):
        try:
            mod = __import__(mod_name)
        except Exception:
            continue
        if mod is not None and hasattr(mod, "PdfReader"):
            ver = getattr(mod, "__version__", "unknown")
            return mod, f"{mod_name}-{ver}"
    return None, None


_PDF_RGB_OP_RE = re.compile(
    r"(?<![0-9A-Za-z./_-])([0-9]*\.?[0-9]+)\s+([0-9]*\.?[0-9]+)\s+([0-9]*\.?[0-9]+)\s+(rg|RG)(?![0-9A-Za-z_])"
)
_PDF_GRAY_OP_RE = re.compile(
    r"(?<![0-9A-Za-z./_-])([0-9]*\.?[0-9]+)\s+(g|G)(?![0-9A-Za-z_])"
)


def transform_pdf_content_stream_colors(stream_bytes: bytes, target_mode: str) -> bytes:
    """Convert PDF content stream RGB color operators to DeviceCMYK or DeviceGray without scientific notation."""
    txt = stream_bytes.decode("latin1")
    if target_mode == "CMYK":
        txt = txt.replace("/DeviceRGB CS", "/DeviceCMYK CS").replace("/DeviceRGB cs", "/DeviceCMYK cs")
        txt = txt.replace("/DeviceGray CS", "/DeviceCMYK CS").replace("/DeviceGray cs", "/DeviceCMYK cs")

        def _rep_rgb_cmyk(m: re.Match[str]) -> str:
            r, g, b = float(m.group(1)), float(m.group(2)), float(m.group(3))
            op = "k" if m.group(4) == "rg" else "K"
            c, mc, y, k = rgb_to_cmyk_tuple(r, g, b)
            return f"{format_pdf_num(c)} {format_pdf_num(mc)} {format_pdf_num(y)} {format_pdf_num(k)} {op}"

        def _rep_gray_cmyk(m: re.Match[str]) -> str:
            v = max(0.0, min(1.0, float(m.group(1))))
            op = "k" if m.group(2) == "g" else "K"
            k = 1.0 - v
            return f"0 0 0 {format_pdf_num(k)} {op}"

        txt = _PDF_RGB_OP_RE.sub(_rep_rgb_cmyk, txt)
        txt = _PDF_GRAY_OP_RE.sub(_rep_gray_cmyk, txt)
    elif target_mode == "Grayscale":
        txt = txt.replace("/DeviceRGB CS", "/DeviceGray CS").replace("/DeviceRGB cs", "/DeviceGray cs")

        def _rep_rgb_gray(m: re.Match[str]) -> str:
            r, g, b = float(m.group(1)), float(m.group(2)), float(m.group(3))
            op = "g" if m.group(4) == "rg" else "G"
            y = rgb_to_gray_val(r, g, b)
            return f"{format_pdf_num(y)} {op}"

        txt = _PDF_RGB_OP_RE.sub(_rep_rgb_gray, txt)
    return txt.encode("latin1")


# ---------------------------------------------------------------------------
# Pure-Python PDF 1.4 Indirect Object Parser & Rewriter (Zero-PyMuPDF Fallback)
# ---------------------------------------------------------------------------

_OBJ_PATTERN = re.compile(rb"(\d+)\s+(\d+)\s+obj\b(.*?)endobj", re.DOTALL)
_STREAM_SPLIT_RE = re.compile(rb"^(.*?\bstream)(?:\r\n|\n)(.*?)(?:\r\n|\n)?endstream\s*$", re.DOTALL)


def _parse_pdf_objects(pdf_bytes: bytes) -> dict[int, dict[str, Any]]:
    objs: dict[int, dict[str, Any]] = {}
    for m in _OBJ_PATTERN.finditer(pdf_bytes):
        obj_num = int(m.group(1))
        gen_num = int(m.group(2))
        body = m.group(3).strip()
        sm = _STREAM_SPLIT_RE.match(body)
        if sm:
            head_bytes = sm.group(1)
            dict_part = head_bytes[: head_bytes.rfind(b"stream")].strip()
            raw_stream = sm.group(2)
            # Trim exact /Length if simple integer length present
            len_m = re.search(rb"/Length\s+(\d+)(?!\s+\d+\s+R)\b", dict_part)
            if len_m:
                decl_len = int(len_m.group(1))
                if decl_len <= len(raw_stream):
                    raw_stream = raw_stream[:decl_len]
            objs[obj_num] = {
                "gen": gen_num,
                "is_stream": True,
                "dict_str": dict_part.decode("latin1", errors="replace"),
                "stream_raw": raw_stream,
            }
        else:
            objs[obj_num] = {
                "gen": gen_num,
                "is_stream": False,
                "dict_str": body.decode("latin1", errors="replace"),
                "stream_raw": None,
            }
    return objs


def _resolve_int_value(val_token: str, objs: dict[int, dict[str, Any]]) -> int | None:
    ref_m = re.match(r"^(\d+)\s+\d+\s+R$", val_token.strip())
    if ref_m:
        target = objs.get(int(ref_m.group(1)))
        if target and not target["is_stream"]:
            s = target["dict_str"].strip()
            if s.isdigit():
                return int(s)
        return None
    if val_token.strip().isdigit():
        return int(val_token.strip())
    return None


def _decompress_obj_stream(obj: dict[str, Any], objs: dict[int, dict[str, Any]]) -> bytes | None:
    if not obj.get("is_stream") or obj.get("stream_raw") is None:
        return None
    raw: bytes = obj["stream_raw"]
    dstr: str = obj["dict_str"]
    len_ref = re.search(r"/Length\s+(\d+\s+\d+\s+R)", dstr)
    if len_ref:
        exact_len = _resolve_int_value(len_ref.group(1), objs)
        if exact_len is not None and exact_len <= len(raw):
            raw = raw[:exact_len]
    if "/FlateDecode" in dstr:
        for cand in (raw, raw.rstrip(b"\r\n")):
            try:
                return zlib.decompress(cand)
            except Exception:
                pass
        return None
    if "/Filter" not in dstr:
        return raw
    return None


def _identify_safe_content_and_font_streams(objs: dict[int, dict[str, Any]]) -> tuple[set[int], set[int]]:
    """Return (content_or_form_xrefs, fontfile_or_cmap_xrefs) so font binaries are NEVER touched."""
    content_xrefs: set[int] = set()
    protected_xrefs: set[int] = set()

    for xnum, obj in objs.items():
        d = obj["dict_str"]
        for pm in re.finditer(r"/(?:FontFile|FontFile2|FontFile3|ToUnicode|CIDSet)\s+(\d+)\s+\d+\s+R", d):
            protected_xrefs.add(int(pm.group(1)))
        if "/Type /Page" in d and "/Type /Pages" not in d:
            cm_arr = re.search(r"/Contents\s*\[([^\]]+)\]", d)
            if cm_arr:
                for rm in re.finditer(r"(\d+)\s+\d+\s+R", cm_arr.group(1)):
                    content_xrefs.add(int(rm.group(1)))
            else:
                cm_one = re.search(r"/Contents\s+(\d+)\s+\d+\s+R", d)
                if cm_one:
                    content_xrefs.add(int(cm_one.group(1)))
        if obj["is_stream"] and re.search(r"/Subtype\s*/Form\b", d):
            content_xrefs.add(xnum)

    content_xrefs -= protected_xrefs
    return content_xrefs, protected_xrefs


def _rebuild_pdf_bytes(objs: dict[int, dict[str, Any]], root_ref: str, info_ref: str | None) -> bytes:
    max_num = max(objs.keys()) if objs else 0
    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: dict[int, int] = {}

    for num in sorted(objs.keys()):
        obj = objs[num]
        offsets[num] = buf.tell()
        gen = obj.get("gen", 0)
        buf.write(f"{num} {gen} obj\n".encode("latin1"))
        if obj["is_stream"]:
            raw_st: bytes = obj["stream_raw"]
            dstr = obj["dict_str"]
            # Update /Length directly to integer byte length
            if re.search(r"/Length\s+\d+\s+\d+\s+R", dstr):
                dstr = re.sub(r"/Length\s+\d+\s+\d+\s+R", f"/Length {len(raw_st)}", dstr)
            elif re.search(r"/Length\s+\d+", dstr):
                dstr = re.sub(r"/Length\s+\d+", f"/Length {len(raw_st)}", dstr)
            else:
                dstr = dstr.rstrip()
                if dstr.endswith(">>"):
                    dstr = dstr[:-2] + f" /Length {len(raw_st)} >>"
            buf.write(dstr.encode("latin1"))
            buf.write(b"\nstream\n")
            buf.write(raw_st)
            buf.write(b"\nendstream\nendobj\n")
        else:
            buf.write(obj["dict_str"].encode("latin1"))
            buf.write(b"\nendobj\n")

    xref_pos = buf.tell()
    total_entries = max_num + 1
    buf.write(f"xref\n0 {total_entries}\n".encode("latin1"))
    buf.write(b"0000000000 65535 f \n")
    for idx in range(1, total_entries):
        if idx in offsets:
            buf.write(f"{offsets[idx]:010d} 00000 n \n".encode("latin1"))
        else:
            buf.write(b"0000000000 65535 f \n")

    info_part = f" /Info {info_ref}" if info_ref else ""
    trailer = (
        f"trailer\n<< /Size {total_entries} /Root {root_ref}{info_part} >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n"
    )
    buf.write(trailer.encode("latin1"))
    return buf.getvalue()


def _unfilter_png_predictor(raw: bytes, width: int, height: int, colors: int) -> bytes | None:
    """Decode PDF FlateDecode PNG predictor (Predictor 10..15, BitsPerComponent 8) scanlines in pure Python."""
    bpp = colors
    row_bytes = width * bpp
    stride = row_bytes + 1
    if len(raw) < height * stride:
        return None
    out = bytearray(height * row_bytes)
    prev = bytearray(row_bytes)
    for y in range(height):
        ftype = raw[y * stride]
        src = raw[y * stride + 1 : (y + 1) * stride]
        cur = bytearray(row_bytes)
        if ftype == 0:
            cur[:] = src
        elif ftype == 1:  # Sub
            for i in range(row_bytes):
                left = cur[i - bpp] if i >= bpp else 0
                cur[i] = (src[i] + left) & 0xFF
        elif ftype == 2:  # Up
            for i in range(row_bytes):
                cur[i] = (src[i] + prev[i]) & 0xFF
        elif ftype == 3:  # Average
            for i in range(row_bytes):
                left = cur[i - bpp] if i >= bpp else 0
                cur[i] = (src[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for i in range(row_bytes):
                a = cur[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                cur[i] = (src[i] + pr) & 0xFF
        else:
            return None
        out[y * row_bytes : (y + 1) * row_bytes] = cur
        prev = cur
    return bytes(out)


def _decode_pdf_image_samples(obj: dict[str, Any], objs: dict[int, dict[str, Any]], w: int, h: int) -> bytes | None:
    dec = _decompress_obj_stream(obj, objs)
    if dec is None:
        return None
    dstr = obj["dict_str"]
    if len(dec) in (w * h * 3, w * h, w * h * 4):
        return dec
    pred_m = re.search(r"/Predictor\s+(\d+)", dstr)
    if pred_m and int(pred_m.group(1)) >= 10:
        col_m = re.search(r"/Colors\s+(\d+)", dstr)
        n_colors = int(col_m.group(1)) if col_m else (3 if "/DeviceRGB" in dstr else (4 if "/DeviceCMYK" in dstr else 1))
        return _unfilter_png_predictor(dec, w, h, n_colors)
    return None
def postprocess_pdf_without_pymupdf(pdf_bytes: bytes, target_mode: str, flatten_alpha: bool) -> bytes:
    """Pure-Python (`zlib` + `Pillow`) PDF stream color conversion and alpha flattener."""
    need_color = target_mode in ("CMYK", "Grayscale")
    if not need_color and not flatten_alpha:
        return pdf_bytes

    root_m = re.search(rb"/Root\s+(\d+\s+\d+\s+R)", pdf_bytes)
    if not root_m:
        return pdf_bytes
    root_ref = root_m.group(1).decode("latin1")
    info_m = re.search(rb"/Info\s+(\d+\s+\d+\s+R)", pdf_bytes)
    info_ref = info_m.group(1).decode("latin1") if info_m else None

    objs = _parse_pdf_objects(pdf_bytes)
    if not objs:
        return pdf_bytes

    content_xrefs, protected_xrefs = _identify_safe_content_and_font_streams(objs)

    # 1. Transform ONLY verified page content and Form XObject streams (also check /Type /Page missing space variations)
    if not content_xrefs:
        for xr, obj in objs.items():
            if xr not in protected_xrefs and obj["is_stream"] and not re.search(r"/Subtype\s*/Image\b", obj["dict_str"]):
                dec = _decompress_obj_stream(obj, objs)
                if dec and (b" rg" in dec or b" RG" in dec or b" cm" in dec):
                    content_xrefs.add(xr)

    if need_color:
        for xr in content_xrefs:
            obj = objs.get(xr)
            if not obj:
                continue
            dec = _decompress_obj_stream(obj, objs)
            if dec is None:
                continue
            new_dec = transform_pdf_content_stream_colors(dec, target_mode)
            comp = zlib.compress(new_dec)
            dstr = obj["dict_str"]
            if "/Filter" not in dstr:
                dstr = dstr[:-2] + " /Filter /FlateDecode >>" if dstr.rstrip().endswith(">>") else dstr
            obj["dict_str"] = dstr
            obj["stream_raw"] = comp

    # 2. Flatten ExtGState transparency dictionaries if requested
    if flatten_alpha:
        for xr, obj in objs.items():
            if xr in protected_xrefs or obj["is_stream"]:
                continue
            dstr = obj["dict_str"]
            if "/CA" in dstr or "/ca" in dstr or "/SMask" in dstr:
                cleaned = re.sub(r"/CA\s+[0-9]*\.?[0-9]+", "/CA 1", dstr)
                cleaned = re.sub(r"/ca\s+[0-9]*\.?[0-9]+", "/ca 1", cleaned)
                cleaned = re.sub(r"/SMask\s+\d+\s+\d+\s+R", "/SMask /None", cleaned)
                obj["dict_str"] = cleaned

    # 3. Convert / flatten FlateDecode Image XObjects via Pillow (including PNG Predictor 10..15)
    smask_targets: set[int] = set()
    for obj in objs.values():
        if obj["is_stream"] and re.search(r"/Subtype\s*/Image\b", obj["dict_str"]):
            sm_m = re.search(r"/SMask\s+(\d+)\s+\d+\s+R", obj["dict_str"])
            if sm_m:
                smask_targets.add(int(sm_m.group(1)))

    for xr, obj in objs.items():
        if not obj["is_stream"] or xr in smask_targets:
            continue
        dstr = obj["dict_str"]
        if not re.search(r"/Subtype\s*/Image\b", dstr):
            continue
        w_m = re.search(r"/Width\s+(\d+)", dstr)
        h_m = re.search(r"/Height\s+(\d+)", dstr)
        bpc_m = re.search(r"/BitsPerComponent\s+(\d+)", dstr)
        if not (w_m and h_m) or (bpc_m and int(bpc_m.group(1)) != 8):
            continue
        w, h = int(w_m.group(1)), int(h_m.group(1))
        dec = _decode_pdf_image_samples(obj, objs, w, h)
        if dec is None:
            continue

        pil_rgb: Image.Image | None = None
        if len(dec) == w * h * 3:
            pil_rgb = Image.frombytes("RGB", (w, h), dec)
        elif len(dec) == w * h:
            pil_rgb = Image.frombytes("L", (w, h), dec).convert("RGB")
        elif len(dec) == w * h * 4:
            pil_rgb = Image.frombytes("CMYK", (w, h), dec).convert("RGB")
        if pil_rgb is None:
            continue

        sm_m = re.search(r"/SMask\s+(\d+)\s+\d+\s+R", dstr)
        sm_xref = int(sm_m.group(1)) if sm_m else 0
        if flatten_alpha and sm_xref in objs:
            sm_dec = _decode_pdf_image_samples(objs[sm_xref], objs, w, h)
            if sm_dec is not None and len(sm_dec) == w * h:
                alpha_im = Image.frombytes("L", (w, h), sm_dec)
                rgba = pil_rgb.copy()
                rgba.putalpha(alpha_im)
                white = Image.new("RGBA", (w, h), (255, 255, 255, 255))
                pil_rgb = Image.alpha_composite(white, rgba).convert("RGB")
                sm_xref = 0

        eff_mode = target_mode if need_color else "RGB"
        if eff_mode == "CMYK":
            out_bytes = pil_rgb.convert("CMYK").tobytes()
            cs_token = "/DeviceCMYK"
        elif eff_mode == "Grayscale":
            out_bytes = pil_rgb.convert("L").tobytes()
            cs_token = "/DeviceGray"
        else:
            out_bytes = pil_rgb.tobytes()
            cs_token = "/DeviceRGB"

        comp_img = zlib.compress(out_bytes)
        smask_str = f" /SMask {sm_xref} 0 R" if (sm_xref > 0 and not flatten_alpha) else ""
        obj["dict_str"] = (
            f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} "
            f"/ColorSpace {cs_token} /BitsPerComponent 8 /Filter /FlateDecode "
            f"/Length {len(comp_img)}{smask_str} >>"
        )
        obj["stream_raw"] = comp_img

    return _rebuild_pdf_bytes(objs, root_ref, info_ref)


def inspect_pdf_without_pymupdf(output_path: Path) -> dict[str, Any]:
    """Inspect a real PDF file on disk using `pypdf` (if present) + pure-Python `zlib` stream readback."""
    raw_bytes = output_path.read_bytes()
    tools_used: list[str] = ["Python-PDF-Xref-Stream-Inspector"]

    pypdf_mod, pypdf_label = get_pypdf_module()
    if pypdf_label:
        tools_used.insert(0, pypdf_label)

    objs = _parse_pdf_objects(raw_bytes)
    if not objs:
        return {"readable": False, "error": "no_pdf_indirect_objects_found", "tools_used": tools_used}

    # Page count and MediaBox
    page_objs = [
        (xr, o)
        for xr, o in sorted(objs.items())
        if "/Type /Page" in o["dict_str"] and "/Type /Pages" not in o["dict_str"]
    ]
    w_pt: float | None = None
    h_pt: float | None = None
    page_count = len(page_objs)
    extracted_text = ""

    if pypdf_mod is not None:
        try:
            reader = pypdf_mod.PdfReader(str(output_path))
            if getattr(reader, "is_encrypted", False):
                return {"readable": False, "error": "encrypted_pdf", "tools_used": tools_used}
            page_count = len(reader.pages)
            if page_count < 1:
                return {"readable": False, "error": "zero_pages", "tools_used": tools_used}
            mb = reader.pages[0].mediabox
            w_pt = float(mb.width)
            h_pt = float(mb.height)
            try:
                extracted_text = reader.pages[0].extract_text() or ""
            except Exception:
                extracted_text = ""
        except Exception as exc:
            return {"readable": False, "error": f"pypdf_read_failed: {exc}", "tools_used": tools_used}
    else:
        if page_count < 1:
            return {"readable": False, "error": "zero_pages", "tools_used": tools_used}
        for search_dict in [page_objs[0][1]["dict_str"]] + [o["dict_str"] for o in objs.values() if "/MediaBox" in o["dict_str"]]:
            mb_m = re.search(
                r"/MediaBox\s*\[\s*([+-]?\d+(?:\.\d+)?)\s+([+-]?\d+(?:\.\d+)?)\s+([+-]?\d+(?:\.\d+)?)\s+([+-]?\d+(?:\.\d+)?)\s*\]",
                search_dict,
            )
            if mb_m:
                w_pt = float(mb_m.group(3)) - float(mb_m.group(1))
                h_pt = float(mb_m.group(4)) - float(mb_m.group(2))
                break

    if w_pt is None or h_pt is None or w_pt <= 0 or h_pt <= 0:
        return {"readable": False, "error": "missing_or_invalid_mediabox", "tools_used": tools_used}

    # Fonts & embedding traversal across indirect objects
    font_names: list[str] = []
    type3_fonts: list[str] = []
    unembedded_fonts: list[str] = []
    lastresort_fonts: list[str] = []

    def _has_fontfile(start_xr: int) -> bool:
        seen: set[int] = set()
        stack = [start_xr]
        while stack:
            cur = stack.pop()
            if cur in seen or cur not in objs:
                continue
            seen.add(cur)
            ds = objs[cur]["dict_str"]
            if re.search(r"/FontFile(?:2|3)?\s+\d+\s+\d+\s+R", ds):
                return True
            for rm in re.finditer(r"/(?:FontDescriptor|DescendantFonts)\s*\[?\s*(\d+)\s+\d+\s+R", ds):
                stack.append(int(rm.group(1)))
        return False

    for xr, o in sorted(objs.items()):
        ds = o["dict_str"]
        if "/Type /Font" in ds and "/Type /FontDescriptor" not in ds:
            if "/Subtype /CIDFontType" in ds:
                # Handled via parent Type0 font
                continue
            bf_m = re.search(r"/BaseFont\s*/([^\s/<>\[\]()]+)", ds)
            bf = bf_m.group(1) if bf_m else f"FontObj_{xr}"
            font_names.append(bf)
            if "/Subtype /Type3" in ds:
                type3_fonts.append(bf)
            if "lastresort" in bf.lower():
                lastresort_fonts.append(bf)
            if "/Subtype /Type3" not in ds and not _has_fontfile(xr):
                unembedded_fonts.append(bf)

    # Decompress content and Form XObject streams for vector, stroke width, CTM image placement & color checks
    content_xrefs, _ = _identify_safe_content_and_font_streams(objs)
    decompressed_streams: list[str] = []
    for xr in sorted(content_xrefs):
        if xr in objs:
            dec = _decompress_obj_stream(objs[xr], objs)
            if dec is not None:
                decompressed_streams.append(dec.decode("latin1", errors="replace"))

    full_content = "\n".join(decompressed_streams)
    vec_count = len(
        re.findall(r"(?<![0-9A-Za-z./_-])(?:S|s|f|F|f\*|B|B\*|b|b\*)(?![0-9A-Za-z_])", full_content)
    )

    # Measure effective stroked widths respecting CTM scaling (`a b c d e f cm` and `<lw> w`)
    stroked_widths: list[float] = []
    placed_xobj_scales: dict[str, list[tuple[float, float]]] = {}
    for st_txt in decompressed_streams:
        ctm_stack: list[tuple[float, float]] = [(1.0, 1.0)]
        cur_w: float | None = None
        for tok_m in re.finditer(
            r"(?:([+-]?\d*\.?\d+)\s+([+-]?\d*\.?\d+)\s+([+-]?\d*\.?\d+)\s+([+-]?\d*\.?\d+)\s+[+-]?\d*\.?\d+\s+[+-]?\d*\.?\d+\s+cm\b)"
            r"|(?:([0-9]*\.?[0-9]+)\s+w\b)"
            r"|(?:(/[^\s/<>\[\]()]+)\s+Do\b)"
            r"|(?<![0-9A-Za-z./_-])(q|Q|S|s|B|B\*|b|b\*)(?![0-9A-Za-z_])",
            st_txt,
        ):
            if tok_m.group(1) is not None:
                a, b_v, c_v, d_v = (
                    float(tok_m.group(1)),
                    float(tok_m.group(2)),
                    float(tok_m.group(3)),
                    float(tok_m.group(4)),
                )
                sx = (a * a + b_v * b_v) ** 0.5
                sy = (c_v * c_v + d_v * d_v) ** 0.5
                px, py = ctm_stack[-1]
                ctm_stack[-1] = (px * sx, py * sy)
            elif tok_m.group(5) is not None:
                cur_w = float(tok_m.group(5))
            elif tok_m.group(6) is not None:
                xname = tok_m.group(6)
                placed_xobj_scales.setdefault(xname, []).append(ctm_stack[-1])
            elif tok_m.group(7) is not None:
                op = tok_m.group(7)
                if op == "q":
                    ctm_stack.append(ctm_stack[-1])
                elif op == "Q" and len(ctm_stack) > 1:
                    ctm_stack.pop()
                elif op in ("S", "s", "B", "B*", "b", "b*") and cur_w is not None and cur_w > 1e-4:
                    sx, sy = ctm_stack[-1]
                    scale = 0.5 * (sx + sy) if (sx > 0 and sy > 0) else 1.0
                    stroked_widths.append(cur_w * scale)

    # Map XObject resource names -> object numbers
    xname_to_xref: dict[str, int] = {}
    for o in objs.values():
        for xm in re.finditer(r"(/Im\w+|/X\w+)\s+(\d+)\s+\d+\s+R", o["dict_str"]):
            xname_to_xref[xm.group(1)] = int(xm.group(2))
    xref_to_scales: dict[int, list[tuple[float, float]]] = {}
    for xn, xnum in xname_to_xref.items():
        if xn in placed_xobj_scales:
            xref_to_scales.setdefault(xnum, []).extend(placed_xobj_scales[xn])

    smask_xrefs: set[int] = set()
    for o in objs.values():
        if o["is_stream"] and re.search(r"/Subtype\s*/Image\b", o["dict_str"]):
            sm_m = re.search(r"/SMask\s+(\d+)\s+\d+\s+R", o["dict_str"])
            if sm_m:
                smask_xrefs.add(int(sm_m.group(1)))

    xobj_details: list[dict[str, Any]] = []
    xobj_dpis: list[float] = []
    corrupt_xobjects: list[str] = []
    for xr, o in sorted(objs.items()):
        if not o["is_stream"] or xr in smask_xrefs:
            continue
        ds = o["dict_str"]
        if not re.search(r"/Subtype\s*/Image\b", ds):
            continue
        wm = re.search(r"/Width\s+(\d+)", ds)
        hm = re.search(r"/Height\s+(\d+)", ds)
        csm = re.search(r"/ColorSpace\s*/([^\s/<>\[\]()]+)", ds)
        sm_m = re.search(r"/SMask\s+(\d+)\s+\d+\s+R", ds)
        iw = int(wm.group(1)) if wm else 0
        ih = int(hm.group(1)) if hm else 0
        cs = csm.group(1) if csm else "DeviceRGB"
        has_smask = sm_m is not None
        dec = _decompress_obj_stream(o, objs)
        dec_ok = dec is not None or "/DCTDecode" in ds
        if not dec_ok:
            corrupt_xobjects.append(f"xref={xr}: stream_decompress_failed")

        scales = xref_to_scales.get(xr, [])
        for sx_pt, sy_pt in scales:
            rw_in = sx_pt / 72.0
            rh_in = sy_pt / 72.0
            if rw_in > 1e-4 and rh_in > 1e-4 and iw > 0 and ih > 0:
                dx = iw / rw_in
                dy = ih / rh_in
                xobj_dpis.append(min(dx, dy))
                xobj_details.append(
                    {
                        "xref": xr,
                        "pixels": [iw, ih],
                        "placed_in": [round(rw_in, 4), round(rh_in, 4)],
                        "effective_dpi": [round(dx, 2), round(dy, 2)],
                        "colorspace": cs,
                        "has_smask": has_smask,
                        "stream_decodable": dec_ok,
                    }
                )
        if not scales and iw > 0 and ih > 0:
            xobj_details.append(
                {
                    "xref": xr,
                    "pixels": [iw, ih],
                    "colorspace": cs,
                    "has_smask": has_smask,
                    "stream_decodable": dec_ok,
                }
            )

    non_opaque_alpha = any(d["has_smask"] for d in xobj_details)
    for o in objs.values():
        if not o["is_stream"]:
            ds = o["dict_str"]
            for am in re.finditer(r"/(?:CA|ca)\s+([0-9]*\.?[0-9]+)", ds):
                if float(am.group(1)) < 0.999:
                    non_opaque_alpha = True
            if re.search(r"/SMask\s+\d+\s+\d+\s+R", ds) and "/Subtype /Image" not in ds:
                non_opaque_alpha = True

    rgb_arr, rast_tool = None, None  # fallback uses only structural PDF evidence
    if rast_tool:
        tools_used.append(rast_tool)

    return {
        "readable": len(corrupt_xobjects) == 0,
        "page_count": page_count,
        "mediabox_pt": [w_pt, h_pt],
        "font_names": font_names,
        "type3_fonts": type3_fonts,
        "unembedded_fonts": unembedded_fonts,
        "lastresort_fonts": lastresort_fonts,
        "extracted_text": extracted_text,
        "vector_path_count": vec_count,
        "stroked_widths": stroked_widths,
        "full_content": full_content,
        "xobj_details": xobj_details,
        "xobj_dpis": xobj_dpis,
        "corrupt_xobjects": corrupt_xobjects,
        "non_opaque_alpha": non_opaque_alpha,
        "rgb_arr": rgb_arr,
        "tools_used": tools_used,
    }
