#!/usr/bin/env python3
"""Flexible normalization and unit conversion for scientific artwork specification JSON."""
from __future__ import annotations

import math
import dataclasses
import json
import re
from pathlib import Path
from typing import Any

MM_PER_INCH = 25.4
PT_PER_INCH = 72.0


@dataclasses.dataclass
class ArtworkSpec:
    raw: dict[str, Any]
    file_name: str
    target_format: str  # "TIFF", "PDF", "EPS"
    format_conflict: str | None

    # Physical dimensions
    width_in: float | None
    height_in: float | None
    width_required_raw: Any
    height_required_raw: Any
    dimension_unit: str  # "mm", "cm", "in", "pt"
    size_tolerance_mm: float

    # Resolution
    dpi: float  # working export DPI (default 300.0 if unspecified)
    dpi_required: float | None
    min_dpi_required: float | None
    dpi_is_minimum: bool

    # Color & Compression
    color_mode: str  # "RGB", "CMYK", "Grayscale", "RGBA"
    color_mode_required: str | None
    tiff_compression: str  # Pillow compression token: "tiff_lzw", "tiff_adobe_deflate", "raw", "packbits"
    compression_required_label: str | None

    # Fonts
    font_families_requested: list[str]
    embed_fonts_required: bool | None
    disallow_type3_fonts: bool
    pdf_fonttype: int  # 42 by default
    ps_fonttype: int  # 42 by default
    min_fontsize_pt: float | None
    max_fontsize_pt: float | None

    # Vector & Transparency
    keep_vector_required: bool | None
    allow_transparency: bool | None  # False => must flatten alpha; True => preserve alpha; None => format-appropriate
    transparent_background: bool

    # Stroke & File Size
    min_linewidth_pt: float | None
    max_file_size_bytes: int | None
    max_file_size_raw: Any

    # Layout adjustment control
    auto_fit_layout: bool


def _first_present(mapping: dict[str, Any], keys: tuple[str, ...]) -> tuple[str | None, Any]:
    for k in keys:
        if k in mapping and mapping[k] is not None:
            return k, mapping[k]
    lower_map = {str(mk).lower(): (str(mk), mv) for mk, mv in mapping.items() if mv is not None}
    for k in keys:
        kl = k.lower()
        if kl in lower_map:
            return lower_map[kl]
    return None, None


def _flatten_sections(raw: dict[str, Any]) -> dict[str, Any]:
    """Build a lookup dict combining top-level keys with common nested section dicts."""
    merged: dict[str, Any] = {}
    section_names = (
        "output", "target", "file", "spec", "specifications", "requirements",
        "size", "dimensions", "physical_size", "canvas", "page_size", "layout",
        "resolution", "image", "color", "compression", "font", "fonts", "typography",
        "transparency", "vector", "line", "lines", "stroke", "limits", "constraints",
    )
    for sec in section_names:
        val = raw.get(sec)
        if isinstance(val, dict):
            for sk, sv in val.items():
                if sk not in merged and sv is not None:
                    merged[f"{sec}.{sk}"] = sv
                    if sk not in raw:
                        merged.setdefault(sk, sv)
    for k, v in raw.items():
        merged[k] = v
    return merged


def _parse_length_to_inches(val: Any, default_unit: str = "mm") -> tuple[float | None, str]:
    if val is None or isinstance(val, bool):
        return None, default_unit
    if isinstance(val, dict):
        _, magnitude = _first_present(val, ("value", "exact", "target", "amount", "magnitude"))
        _, unit = _first_present(val, ("unit", "units"))
        if magnitude is not None:
            if unit is not None and str(unit).strip().lower() not in {
                "mm","millimeter","millimeters","毫米","cm","centimeter","centimeters","厘米",
                "in","inch","inches",'"',"英寸","pt","point","points","磅"
            }:
                raise ValueError(f"Unsupported physical length unit: {unit!r}")
            return _parse_length_to_inches(magnitude, _canonical_unit(unit) if unit else default_unit)
        for u in ("mm","cm","in","pt"):
            if u in val:
                return _parse_length_to_inches(val[u],u)
        return None,default_unit
    if isinstance(val, (int, float)):
        fval = float(val)
        if not math.isfinite(fval) or fval <= 0:
            return None, default_unit
        return _convert_unit_to_inches(fval, default_unit), default_unit
    if isinstance(val, str):
        s = val.strip().lower()
        m = re.match(r"^([+-]?\d+(?:\.\d+)?)\s*(mm|millimeters?|cm|centimeters?|in|inch|inches|pt|points?|毫米|厘米|英寸|磅)?$", s)
        if m:
            num = float(m.group(1))
            if not math.isfinite(num) or num <= 0:
                return None, default_unit
            u = _canonical_unit(m.group(2) or default_unit)
            return _convert_unit_to_inches(num, u), u
    return None, default_unit


def _canonical_unit(u: str | None) -> str:
    if not u:
        return "mm"
    ul = str(u).strip().lower()
    if ul in ("mm", "millimeter", "millimeters", "毫米"):
        return "mm"
    if ul in ("cm", "centimeter", "centimeters", "厘米"):
        return "cm"
    if ul in ("in", "inch", "inches", '"', "英寸"):
        return "in"
    if ul in ("pt", "point", "points", "磅"):
        return "pt"
    return "mm"


def _convert_unit_to_inches(val: float, unit: str) -> float:
    u = _canonical_unit(unit)
    if u == "mm":
        return val / MM_PER_INCH
    if u == "cm":
        return (val * 10.0) / MM_PER_INCH
    if u == "in":
        return val
    if u == "pt":
        return val / PT_PER_INCH
    return val / MM_PER_INCH


def inches_to_unit(val_in: float, unit: str) -> float:
    u = _canonical_unit(unit)
    if u == "mm":
        return val_in * MM_PER_INCH
    if u == "cm":
        return (val_in * MM_PER_INCH) / 10.0
    if u == "in":
        return val_in
    if u == "pt":
        return val_in * PT_PER_INCH
    return val_in * MM_PER_INCH


def _normalize_format(fmt_str: str | None) -> str | None:
    if not fmt_str:
        return None
    s = str(fmt_str).strip().lstrip(".").upper()
    if s in ("TIFF", "TIF"):
        return "TIFF"
    if s == "PDF":
        return "PDF"
    if s in ("EPS", "EPSF"):
        return "EPS"
    return s


def _normalize_color_mode(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, dict):
        _, value = _first_present(val, ("mode", "space", "color_space", "value", "name", "required", "target"))
        if not isinstance(value, str):
            raise ValueError("Expected a named color space in the color specification")
        return _normalize_color_mode(value)
    s = str(val).strip().upper().replace("-", "_").replace(" ", "_")
    if s in ("RGB", "SRGB", "DEVICE_RGB", "DEVICERGB", "TRUECOLOR", "24BIT"):
        return "RGB"
    if s in ("RGBA", "RGB_ALPHA", "32BIT"):
        return "RGBA"
    if s in ("CMYK", "DEVICE_CMYK", "DEVICECMYK", "PROCESS_CMYK", "PRINT_CMYK"):
        return "CMYK"
    if s in ("GRAYSCALE", "GREYSCALE", "GRAY", "GREY", "L", "DEVICE_GRAY", "DEVICEGRAY", "8BIT_GRAY", "MONOCHROME", "BW", "灰度"):
        return "Grayscale"
    return str(val).strip()


def _normalize_compression(val: Any) -> tuple[str, str]:
    """Return (pillow_compression_token, canonical_label)."""
    if isinstance(val, dict):
        _, token = _first_present(val, ("method", "type", "codec", "value", "name", "algorithm"))
        if token is None:
            raise ValueError("Compression object must describe a codec.")
        return _normalize_compression(token)
    if val is None or val is False:
        if val is False:
            return "raw", "none"
        return "tiff_lzw", "lzw"
    s = str(val).strip().lower().replace("-", "_").replace(" ", "_")
    if s in ("lzw", "tiff_lzw", "5"):
        return "tiff_lzw", "lzw"
    if s in ("deflate", "zip", "zlib", "adobe_deflate", "tiff_adobe_deflate", "tiff_deflate", "8", "32946"):
        return "tiff_adobe_deflate", "deflate"
    if s in ("none", "raw", "uncompressed", "no", "false", "1", "无压缩", "不压缩"):
        return "raw", "none"
    if s in ("packbits", "rle", "32773"):
        return "packbits", "packbits"
    return s, s


def _parse_file_size_bytes(merged: dict[str, Any]) -> tuple[int | None, Any]:
    mb_keys = ("max_file_size_mb", "max_size_mb", "file_size_limit_mb", "size_limit_mb", "max_mb", "max_filesize_mb")
    kb_keys = ("max_file_size_kb", "max_size_kb", "file_size_limit_kb", "size_limit_kb", "max_kb")
    b_keys = ("max_file_size_bytes", "max_size_bytes", "max_bytes", "file_size_limit_bytes","max_filesize_bytes")
    gen_keys = ("max_file_size", "file_size_limit", "max_size", "file_size_max")

    _, v = _first_present(merged, b_keys)
    if isinstance(v, (int, float)) and v > 0:
        return int(round(float(v))), v

    _, v = _first_present(merged, kb_keys)
    if isinstance(v, (int, float)) and v > 0:
        return int(round(float(v) * 1024)), f"{v} KB"

    _, v = _first_present(merged, mb_keys)
    if isinstance(v, (int, float)) and v > 0:
        return int(round(float(v) * 1024 * 1024)), f"{v} MB"

    _, v = _first_present(merged, gen_keys)
    if v is not None:
        if isinstance(v, (int, float)) and v > 0:
            # Heuristic: values >= 100_000 are bytes; values <= 500 are MB unless KB
            if v >= 50_000:
                return int(round(float(v))), f"{int(v)} B"
            return int(round(float(v) * 1024 * 1024)), f"{v} MB"
        if isinstance(v, str):
            m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*(b|bytes?|kb|kib|mb|mib|gb|gib)?\s*$", v.strip().lower())
            if m:
                num = float(m.group(1))
                u = (m.group(2) or "mb").lower()
                mult = 1
                if u in ("kb", "kib"):
                    mult = 1024
                elif u in ("mb", "mib"):
                    mult = 1024 * 1024
                elif u in ("gb", "gib"):
                    mult = 1024 * 1024 * 1024
                return int(round(num * mult)), v.strip()
        if isinstance(v, dict):
            return _parse_file_size_bytes(v)
    return None, None


def _parse_dimensions(raw: dict[str, Any], merged: dict[str, Any]) -> tuple[float | None, float | None, Any, Any, str]:
    _, explicit_unit = _first_present(merged, ("unit", "units", "size_unit", "dimension_unit", "physical_unit"))
    base_unit = _canonical_unit(str(explicit_unit)) if explicit_unit else "mm"

    # Unit-suffixed keys take highest priority
    unit_key_pairs = [
        (("width_mm", "w_mm", "target_width_mm", "physical_width_mm", "figure_width_mm"), ("height_mm", "h_mm", "target_height_mm", "physical_height_mm", "figure_height_mm"), "mm"),
        (("width_cm", "w_cm"), ("height_cm", "h_cm"), "cm"),
        (("width_in", "width_inch", "width_inches", "w_in"), ("height_in", "height_inch", "height_inches", "h_in"), "in"),
        (("width_pt", "w_pt"), ("height_pt", "h_pt"), "pt"),
    ]
    # Resolve each axis separately: width_mm and height_cm may coexist.
    axes = [None, None]
    def assign(i, raw_value, default):
        if axes[i] is not None or raw_value is None:
            return
        inches, u = _parse_length_to_inches(raw_value, default)
        if inches is None:
            label = "width" if i==0 else "height"
            raise ValueError(f"Invalid physical {label}: {raw_value!r}")
        axes[i] = (inches, raw_value, u)
    def named(obj):
        for w_keys,h_keys,u in unit_key_pairs:
            for i,keys in enumerate((w_keys,h_keys)):
                _,v=_first_present(obj,keys)
                assign(i,v,u)
    named(merged)
    for aliases,u in [
        (("size_mm","figsize_mm","dimensions_mm"),"mm"),
        (("size_cm","figsize_cm","dimensions_cm"),"cm"),
        (("size_in","figsize_in","figsize_inch","dimensions_in"),"in"),
        (("size_pt","figsize_pt","dimensions_pt"),"pt"),
        (("size","dimensions","physical_size","figsize","canvas_size","page_size"),base_unit),
    ]:
        _,pair=_first_present(merged,aliases)
        if isinstance(pair,(tuple,list)) and len(pair)==2:
            assign(0,pair[0],u)
            assign(1,pair[1],axes[0][2] if axes[0] else u)
        elif isinstance(pair,dict):
            named(pair)
            _,unit=_first_present(pair,("unit","units"))
            for i,ks in enumerate((("width","w"),("height","h"))):
                _,val=_first_present(pair,ks)
                assign(i,val,_canonical_unit(unit) if unit else u)
    for i,ks in enumerate((("width","target_width","canvas_width","page_width"),("height","target_height","canvas_height","page_height"))):
        _,v=_first_present(merged,ks)
        assign(i,v,base_unit)
    wu,hu=axes[0] or (None,None,None),axes[1] or (None,None,None)
    return wu[0],hu[0],wu[1],hu[1],wu[2] or hu[2] or base_unit


def _parse_dpi(merged: dict[str, Any], target_format: str) -> tuple[float, float | None, float | None, bool]:
    _, exact_v = _first_present(merged, ("dpi", "resolution_dpi", "target_dpi", "export_dpi", "raster_dpi", "bitmap_dpi"))
    _, min_v = _first_present(merged, ("min_dpi", "minimum_dpi", "min_resolution_dpi", "min_bitmap_dpi", "min_image_dpi", "min_raster_dpi", "min_embedded_dpi", "min_effective_dpi", "minimum_image_dpi"))
    if exact_v is None and isinstance(merged.get("resolution"), (int, float, str)):
        exact_v = merged["resolution"]
    elif isinstance(merged.get("resolution"), dict):
        rd = merged["resolution"]
        if exact_v is None:
            _, exact_v = _first_present(rd, ("dpi", "value", "target", "exact"))
            if exact_v is not None and not isinstance(exact_v,dict) and ("unit" in rd or "units" in rd):
                exact_v = {"value":exact_v,"unit":rd.get("unit",rd.get("units"))}
        if min_v is None:
            _, min_v = _first_present(rd, ("min", "min_dpi", "minimum"))

    dpi_is_min = False
    dpi_req: float | None = None
    min_req: float | None = None

    def _to_num(v: Any) -> tuple[float, bool]:
        unit = None
        minimum = False
        if isinstance(v, dict):
            key, number = _first_present(v, ("exact", "value", "target", "required", "min", "minimum", "dpi", "amount"))
            unit = v.get("unit", v.get("units"))
            minimum = str(key).lower() in {"minimum", "min"} or str(v.get("operator", "")) in {">=", "≥"}
            v = number
        m = re.fullmatch(r"\s*(>=|≥|min(?:imum)?|at least)?\s*(\d+(?:\.\d+)?)\s*(dpi|ppi|dpcm|ppcm|dots/cm|pixels/cm|px/cm|pixels/in|px/in)?\s*", str(v), re.I)
        if not m or not (0 < float(m[2]) < math.inf):
            raise ValueError(f"Expected positive resolution, received {v!r}")
        number = float(m[2])
        u = str(m[3] or unit or "dpi").strip().lower()
        if u in {"dpcm","ppcm","dots/cm","pixels/cm","px/cm"}:
            number *= 2.54
        elif u not in {"dpi","ppi","pixels/in","px/in","dots per inch","pixels per inch"}:
            raise ValueError(f"Unsupported resolution unit {u!r}")
        return number, bool(m[1]) or minimum

    if exact_v is not None:
        dpi_req, is_ge = _to_num(exact_v)
        if is_ge:
            dpi_is_min = True
            min_req = dpi_req
    if min_v is not None:
        min_parsed, _ = _to_num(min_v)
        if min_parsed is not None:
            min_req = min_parsed
            if dpi_req is None:
                dpi_req = min_parsed
                dpi_is_min = True

    working_dpi = dpi_req if (dpi_req and dpi_req > 0) else (600.0 if target_format == "TIFF" else 300.0)
    if dpi_req is None:
        working_dpi = 300.0
    return working_dpi, dpi_req, min_req, dpi_is_min


def _parse_fonts(raw: dict[str, Any], merged: dict[str, Any]) -> tuple[list[str], bool | None, bool, int, int, float | None, float | None]:
    families: list[str] = []
    _, fval = _first_present(merged, ("font_family", "font_families", "font_name", "typeface", "required_font", "allowed_fonts"))
    if fval is None and isinstance(raw.get("font"), str):
        fval = raw["font"]
    elif fval is None and isinstance(raw.get("fonts"), list):
        fval = raw["fonts"]
    elif fval is None and isinstance(raw.get("font"), dict):
        fd = raw["font"]
        _, fval = _first_present(fd, ("family", "name", "font_family", "families", "allowed"))
    elif fval is None and isinstance(raw.get("fonts"), dict):
        fd = raw["fonts"]
        _, fval = _first_present(fd, ("family", "name", "font_family", "families", "allowed"))

    if isinstance(fval, str) and fval.strip():
        # Split on comma or slash if multiple alternatives listed e.g. "Arial / Helvetica"
        for part in re.split(r"[,/]|(?:\s+or\s+)", fval):
            clean = part.strip()
            if clean:
                families.append(clean)
    elif isinstance(fval, list):
        for item in fval:
            if isinstance(item, str) and item.strip():
                families.append(item.strip())

    embed_req: bool | None = None
    _, emb = _first_present(merged, ("embed_fonts", "fonts_embedded", "require_embedded_fonts", "font_embed", "font_embedding", "embedded_fonts", "subset_fonts"))
    if emb is None and isinstance(raw.get("font"), dict):
        _, emb = _first_present(raw["font"], ("embed", "embedded", "embedding"))
    if isinstance(emb,dict):
        _, emb = _first_present(emb, ("required","value","embed","embedded"))
    if isinstance(emb, bool):
        embed_req = emb
    elif isinstance(emb, str):
        el = emb.strip().lower()
        if el in ("true", "yes", "required", "must", "subset", "type42", "truetype", "embedded", "1"):
            embed_req = True
        elif el in ("false", "no", "none", "0"):
            embed_req = False

    disallow_t3 = True
    _, allow_t3 = _first_present(merged, ("allow_type3", "allow_type3_fonts"))
    _, no_t3 = _first_present(merged, ("no_type3", "disallow_type3", "forbid_type3"))
    if allow_t3 is True:
        disallow_t3 = False
    if no_t3 is True:
        disallow_t3 = True

    pdf_ft = 42
    ps_ft = 42
    _, ft = _first_present(merged, ("pdf_fonttype", "fonttype", "font_type"))
    if isinstance(ft, int) and ft in (3, 42):
        pdf_ft = ft
        ps_ft = ft
    elif isinstance(ft, str) and "42" in ft:
        pdf_ft = 42
        ps_ft = 42
        embed_req = True if embed_req is None else embed_req

    _, min_fs = _first_present(merged, ("min_fontsize_pt", "min_font_size_pt", "min_font_size", "fontsize_min_pt"))
    _, max_fs = _first_present(merged, ("max_fontsize_pt", "max_font_size_pt", "max_font_size", "fontsize_max_pt"))
    min_fs_f = float(min_fs) if isinstance(min_fs, (int, float)) and min_fs > 0 else None
    max_fs_f = float(max_fs) if isinstance(max_fs, (int, float)) and max_fs > 0 else None

    return families, embed_req, disallow_t3, pdf_ft, ps_ft, min_fs_f, max_fs_f


def _parse_transparency(raw: dict[str, Any], merged: dict[str, Any], color_mode: str) -> tuple[bool | None, bool]:
    allow_trans: bool | None = None
    trans_bg = False

    _, bg_v = _first_present(merged, ("transparent_background", "background"))
    if bg_v is True or (isinstance(bg_v, str) and bg_v.strip().lower() in ("transparent", "none", "alpha")):
        trans_bg = True
    elif isinstance(bg_v, str) and bg_v.strip().lower() in ("white", "opaque", "#ffffff", "#fff"):
        trans_bg = False

    _, flat_v = _first_present(merged, ("flatten_transparency", "flatten_alpha", "require_opaque", "no_transparency", "disallow_transparency"))
    if flat_v is True or (isinstance(flat_v, str) and flat_v.strip().lower() in ("true", "yes", "1", "white")):
        allow_trans = False
        trans_bg = False

    _, tr_v = _first_present(merged, ("allow_transparency", "transparency_allowed", "transparency", "transparent", "alpha"))
    if isinstance(tr_v, dict):
        if tr_v.get("allow") is False or tr_v.get("allowed") is False or tr_v.get("flatten") is True:
            allow_trans = False
        elif tr_v.get("allow") is True or tr_v.get("allowed") is True or tr_v.get("preserve") is True:
            allow_trans = True
        if tr_v.get("background") == "transparent":
            trans_bg = True
    elif isinstance(tr_v, bool):
        if allow_trans is None:
            allow_trans = tr_v
            if tr_v is True and "transparent" in raw:
                trans_bg = True
    elif isinstance(tr_v, str):
        tl = tr_v.strip().lower()
        if tl in ("false", "no", "none", "disallow", "disallowed", "forbid", "forbidden", "flatten", "flattened", "opaque"):
            allow_trans = False
            trans_bg = False
        elif tl in ("true", "yes", "allow", "allowed", "preserve", "keep", "rgba"):
            allow_trans = True

    if color_mode == "RGBA":
        if allow_trans is None:
            allow_trans = True

    return allow_trans, trans_bg


def _parse_min_linewidth_pt(merged: dict[str, Any]) -> float | None:
    pt_keys = (
        "min_linewidth_pt", "min_line_width_pt", "line_width_min_pt",
        "min_stroke_pt", "min_stroke_width_pt", "min_linewidth", "min_line_width", "minimum_linewidth_pt", "minimum_line_width_pt", "stroke.min_pt", "line.min_pt",
    )
    mm_keys = ("min_linewidth_mm", "min_line_width_mm", "min_stroke_mm")

    _, v_mm = _first_present(merged, mm_keys)
    if isinstance(v_mm, (int, float)) and v_mm > 0:
        return float(v_mm) * PT_PER_INCH / MM_PER_INCH

    _, v_pt = _first_present(merged, pt_keys)
    if isinstance(v_pt, dict):
        inches, _ = _parse_length_to_inches(v_pt, "pt")
        if inches is None:
            raise ValueError("Expected a positive line width")
        return inches * PT_PER_INCH
    if isinstance(v_pt, (int, float)) and not isinstance(v_pt, bool) and v_pt > 0:
        return float(v_pt)
    if isinstance(v_pt, str):
        m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*(pt|points?|mm)?\s*$", v_pt.strip().lower())
        if m:
            num = float(m.group(1))
            u = m.group(2) or "pt"
            return num * (PT_PER_INCH / MM_PER_INCH) if u == "mm" else num
    if isinstance(merged.get("line_width"), dict):
        return _parse_min_linewidth_pt({"min_linewidth_pt": merged["line_width"].get("min_pt") or merged["line_width"].get("min")})
    return None


def parse_spec_file(spec_path: Path) -> ArtworkSpec:
    raw = json.loads(spec_path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError(f"Requirements JSON root must be an object, got {type(raw).__name__}")
    return parse_spec_dict(raw)


def parse_spec_dict(raw: dict[str, Any]) -> ArtworkSpec:
    merged = _flatten_sections(raw)

    for sec in ("output", "target", "spec", "requirements", "specifications"):
        if isinstance(raw.get(sec), dict):
            for key, val in _flatten_sections(raw[sec]).items():
                merged.setdefault(key, val)
    _, fname_raw = _first_present(merged, ("file_name", "filename", "output_file", "output_filename", "target_file", "name"))
    _, fmt_raw = _first_present(merged, ("format", "file_format", "output_format", "target_format", "fmt"))

    ext_fmt: str | None = None
    if isinstance(fname_raw, str) and fname_raw.strip():
        fname = Path(fname_raw.strip()).name
        suf = Path(fname).suffix.lstrip(".")
        if suf:
            ext_fmt = _normalize_format(suf)
    else:
        fname = ""

    explicit_fmt = _normalize_format(str(fmt_raw)) if fmt_raw is not None else None
    format_conflict: str | None = None

    if explicit_fmt and ext_fmt and explicit_fmt != ext_fmt:
        format_conflict = (
            f"Requested format '{explicit_fmt}' conflicts with file_name '{fname}' extension '{ext_fmt}'."
        )
        # Keep exact requested file_name as mandated by task.md ("按配置中 file_name 字段指定名称"),
        # and use extension format if file_name has a recognized extension so the written file matches its extension,
        # while recording format_conflict so preflight catches the inconsistent spec if applicable.
        target_format = ext_fmt if ext_fmt in ("TIFF", "PDF", "EPS") else explicit_fmt
    else:
        target_format = explicit_fmt or ext_fmt or "PDF"

    if not fname:
        ext_map = {"TIFF": ".tiff", "PDF": ".pdf", "EPS": ".eps"}
        fname = f"figure{ext_map.get(target_format, '.pdf')}"
    elif not Path(fname).suffix:
        ext_map = {"TIFF": ".tiff", "PDF": ".pdf", "EPS": ".eps"}
        fname = f"{fname}{ext_map.get(target_format, '.pdf')}"

    w_in, h_in, w_raw, h_raw, dim_unit = _parse_dimensions(raw, merged)

    working_dpi, dpi_req, min_dpi_req, dpi_is_min = _parse_dpi(merged, target_format)

    _, tol_raw = _first_present(merged, ("size_tolerance_mm", "dimension_tolerance_mm", "tolerance_mm"))
    if isinstance(tol_raw, (int, float)) and tol_raw > 0:
        tol_mm = float(tol_raw)
    else:
        # At least 0.5 mm, or 1.1 pixel pitch for low-DPI TIFF
        pixel_mm = (MM_PER_INCH / working_dpi) * 1.1 if target_format == "TIFF" and working_dpi > 0 else 0.0
        tol_mm = max(0.5, pixel_mm)

    _, cm_raw = _first_present(merged, ("color_mode", "colour_mode", "colormode", "color_space", "colorspace", "mode"))
    if cm_raw is None and isinstance(merged.get("color"), (str,dict)):
        cm_raw = merged["color"]
    cm_norm = _normalize_color_mode(cm_raw)
    # In the 12-field journal interface color_mode applies only to TIFF.
    # General-purpose CLI specifications may explicitly request vector conversion.
    if target_format in ("PDF","EPS") and {"journal","file_name","width_mm","max_height_mm","max_file_size_mb","format"} <= raw.keys():
        cm_norm = None
    color_mode = cm_norm or "RGB"

    _, comp_raw = _first_present(merged, ("compression", "tiff_compression", "compress"))
    comp_token, comp_label = _normalize_compression(comp_raw)
    comp_req_label = comp_label if comp_raw is not None else None

    (
        font_families,
        embed_req,
        disallow_t3,
        pdf_ft,
        ps_ft,
        min_fs_pt,
        max_fs_pt,
    ) = _parse_fonts(raw, merged)

    _, kv_raw = _first_present(merged, ("keep_vector", "preserve_vector", "require_vector", "vector_required", "vector", "vector_graphics", "is_vector"))
    keep_vec: bool | None = None
    if isinstance(kv_raw, bool):
        keep_vec = kv_raw
    elif isinstance(kv_raw, str):
        if kv_raw.strip().lower() in ("true", "yes", "required", "1"):
            keep_vec = True
        elif kv_raw.strip().lower() in ("false", "no", "0"):
            keep_vec = False
    elif target_format in ("PDF", "EPS"):
        keep_vec = True

    allow_trans, trans_bg = _parse_transparency(raw, merged, color_mode)
    if target_format == "TIFF" and trans_bg and allow_trans is not False and cm_norm is None:
        color_mode, allow_trans = "RGBA", True
    min_lw_pt = _parse_min_linewidth_pt(merged)
    max_bytes, max_size_raw = _parse_file_size_bytes(merged)

    _, autofit_raw = _first_present(merged, ("auto_fit_layout", "prevent_clipping", "fix_clipping"))
    auto_fit = False if autofit_raw is False else True

    return ArtworkSpec(
        raw=raw,
        file_name=fname,
        target_format=target_format,
        format_conflict=format_conflict,
        width_in=w_in,
        height_in=h_in,
        width_required_raw=w_raw,
        height_required_raw=h_raw,
        dimension_unit=dim_unit,
        size_tolerance_mm=tol_mm,
        dpi=working_dpi,
        dpi_required=dpi_req,
        min_dpi_required=min_dpi_req,
        dpi_is_minimum=dpi_is_min,
        color_mode=color_mode,
        color_mode_required=cm_norm,
        tiff_compression=comp_token,
        compression_required_label=comp_req_label,
        font_families_requested=font_families,
        embed_fonts_required=embed_req if embed_req is not None else (True if target_format in ("PDF", "EPS") else None),
        disallow_type3_fonts=disallow_t3,
        pdf_fonttype=pdf_ft,
        ps_fonttype=ps_ft,
        min_fontsize_pt=min_fs_pt,
        max_fontsize_pt=max_fs_pt,
        keep_vector_required=keep_vec,
        allow_transparency=allow_trans,
        transparent_background=trans_bg,
        min_linewidth_pt=min_lw_pt,
        max_file_size_bytes=max_bytes,
        max_file_size_raw=max_size_raw,
        auto_fit_layout=auto_fit,
    )
