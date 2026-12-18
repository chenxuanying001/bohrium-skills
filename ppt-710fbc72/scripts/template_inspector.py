#!/usr/bin/env python3
"""OpenXML Multi-Master Template Dissector, OPC Source Inventory & Paged Paper Indexer (v3.0).

Capabilities:
1. `inspect_template_pptx`: Fingerprints every `slide_master` and `slide_layout` by OPC `partname`,
   placeholder topology (resolving layout -> master `<a:xfrm>` inheritance), `<a:clrScheme>`,
   per-layout `<p:clrMapOvr>` overrides, `<a:fontScheme>` (`<a:latin>`, `<a:ea>`, `script="Hans"`),
   2D obstacle-aware `safe_content_box` (clearing top/bottom banners AND left/right sidebar logos),
   and detects inherited demo textboxes for safe cleanup.
2. `inspect_starting_deck`: Builds an immutable source inventory keyed by `SRC_S{slide}_SHP{id}`
   capturing rich-text runs (superscripts, subscripts, hyperlinks), non-cover subtitles, merged tables,
   multi-plot/XY/combo/error-bar native charts + workbooks, nested groups + connectors, SmartArt/OLE
   relationships, and cropped/rotated/SVG-backed pictures for lossless transitive OPC migration.
3. `inspect_paper_sources`: Reconstructs two-column XY-cut reading order, extracts spatially
   caption-fenced 300-DPI figure panels (never letting a late-page logo steal Fig. 1's caption),
   extracts verified PDF/Markdown/LaTeX table cells (`page.find_tables`), and emits a paged
   `source_index` with stable IDs (`P_...`, `FIG_...`, `TBL_...`) and exact two-sided numeric matching.
"""
from __future__ import annotations

import hashlib
import io
import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

EMU_PER_INCH = 914400
EMU_PER_PT = 12700

NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
    "dgm": "http://schemas.openxmlformats.org/drawingml/2006/diagram",
    "asvg": "http://schemas.microsoft.com/office/drawing/2016/SVG/main",
}

PH_TYPE_NAMES = {
    1: "TITLE",
    2: "BODY",
    3: "CENTER_TITLE",
    4: "SUBTITLE",
    5: "VERTICAL_BODY",
    6: "VERTICAL_TITLE",
    7: "OBJECT",
    8: "CHART",
    9: "BITMAP",
    10: "MEDIA_CLIP",
    11: "ORG_CHART",
    12: "TABLE",
    13: "SLIDE_NUMBER",
    14: "HEADER",
    15: "FOOTER",
    16: "DATE",
    18: "PICTURE",
}

DEMO_TEXT_MARKERS = (
    "click to add", "click to edit", "lorem ipsum", "sample layout", "demo text",
    "在此输入", "点击添加", "单击此处", "样板文字", "示例文本", "模板示例",
)

PREFERRED_CJK_FONTS = [
    "Noto Sans CJK SC",
    "Source Han Sans SC",
    "Source Han Sans CN",
    "Microsoft YaHei",
    "微软雅黑",
    "PingFang SC",
    "WenQuanYi Micro Hei",
    "WenQuanYi Zen Hei",
    "SimHei",
    "黑体",
    "DengXian",
    "等线",
    "Noto Serif CJK SC",
    "SimSun",
]

PREFERRED_LATIN_FONTS = [
    "Calibri",
    "Arial",
    "Liberation Sans",
    "DejaVu Sans",
    "Helvetica",
    "Segoe UI",
    "Roboto",
    "Noto Sans",
    "Times New Roman",
    "Liberation Serif",
]

QUANT_PATTERN = re.compile(
    r"(?:(?<![A-Za-z0-9_])(?:p|n|R2|r)\s*(?:[<>]=|[<≤≥=>])\s*[+\-−]?\d+(?:\.\d+)?(?:e[+\-]?\d+)?)"
    r"|(?:(?<![A-Za-z0-9_.])[+\-−~≈<>≤≥]?\d+(?:,\d{3})*(?:\.\d+)?(?:[eE][+\-]?\d+)?"
    r"(?:\s*[±+\-–]\s*\d+(?:\.\d+)?)?\s*"
    r"(?:%|‰|°C|ms|μs|µs|us|ns|s|h|min|K|MPa|kPa|GPa|eV|meV|nm|μm|µm|mm|cm|m/s|g/L|mg/L|mg/h|"
    r"mmol(?:/L|/g(?:/h)?)?|μmol(?:/g(?:/h)?)?|µmol(?:/g(?:/h)?)?|mol/L|mol|kJ/mol|wt%|dB|Hz|kHz|MHz|GHz|"
    r"nT(?:/cm)?|fT/Hz1/2|FPS|Ω·cm2|mA·cm-2|mA·cm2|mAh/g|Wh/kg|V|mV|mA(?:/cm2)?|M|×|fold|倍|GB|MB|KiB|MiB|GiB|TB|pp|个百分点|percentage\s+points?)"
    r"(?![A-Za-z0-9_/%°·]))"
    ,
    re.IGNORECASE,
)

FIG_CAPTION_RE = re.compile(
    r"^\s*(?:Fig(?:ure)?\.?|FIG(?:URE)?\.?|图)\s*(S?\d+[A-Za-z]?(?:[-–.]\d+)?)\s*(?:[:：.|—\-]\s*|\s+)(.+)$",
    re.IGNORECASE,
)
TBL_CAPTION_RE = re.compile(
    r"^\s*(?:Table|TABLE|Tab\.?|表)\s*(S?\d+[A-Za-z]?(?:[-–.]\d+)?)\s*(?:[:：.|—\-]\s*|\s+)(.+)$",
    re.IGNORECASE,
)
PROSE_VERB_START_RE = re.compile(
    r"^(?:shows?|illustrates?|demonstrates?|summarizes?|compares?|depicts?|reveals?|confirms?|drops?|indicates?|presents?|compares?|reports?|lists?|is\s+|are\s+|was\s+|were\s+|in\s+|展示|显示|表明|给出|对比|说明)",
    re.IGNORECASE,
)
HEADING_RE = re.compile(
    r"^(?:#{1,3}\s*|\d+(?:\.\d+)*\.?\s+|[IVX]+\.\s+)?(Abstract|摘要|Introduction|引言|研究背景|Background|Problem(?:\s+Statement)?|Related Work|(?:Proposed\s+)?Method(?:s|ology)?|Framework|研究方法|方法|模型|(?:Experimental\s+)?(?:Setup|Results?)(?:\s+and\s+Discussion)?|Experiments?|实验结果|结果与分析|Ablation(?:\s+Study)?|Discussion|Limitations?|局限性|限制与讨论|Conclusion(?:s)?|结论|总结)\b[:：.\s]*(.*)$",
    re.IGNORECASE,
)


def _import_pymupdf():
    try:
        import pymupdf  # type: ignore
        return pymupdf
    except ImportError:
        import fitz  # type: ignore
        return fitz


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = (hex_color or "").lstrip("#").strip()
    if len(h) != 6:
        return (255, 255, 255)
    try:
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    except ValueError:
        return (255, 255, 255)


def relative_luminance(hex_color: str) -> float:
    r, g, b = hex_to_rgb(hex_color)
    vals = []
    for c in (r / 255.0, g / 255.0, b / 255.0):
        vals.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2]


def wcag_contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    l1 = relative_luminance(fg_hex)
    l2 = relative_luminance(bg_hex)
    lighter, darker = max(l1, l2), min(l1, l2)
    return round((lighter + 0.05) / (darker + 0.05), 2)


def extract_quantitative_tokens(text: str) -> list[str]:
    seen: list[str] = []
    for m in QUANT_PATTERN.finditer((text or "").replace("％", "%")):
        tok = " ".join(m.group(0).split())
        if tok not in seen:
            seen.append(tok)
    return seen


def contains_quant_token_exact(haystack: str, token: str) -> bool:
    """Two-sided boundary-exact quantitative token check ('8 ms' != '68 ms', '1.4%' != '1.45%')."""
    if not token:
        return True
    def canon(text: str) -> str:
        # Keep unit case and significant decimal digits; collapse equivalent typography.
        clean = " ".join((text or "").split()).translate(str.maketrans({
            "−": "-", "µ": "μ", "％": "%", "≥": ">=", "≤": "<=", "＋": "+"
        }))
        clean = re.sub(r"(?i:percentage\s+points?)|个百分点", "pp", clean)
        clean = re.sub(r"\s*([<>=])\s*", r"\1", clean)
        clean = re.sub(r"\s*±\s*", " ± ", clean)
        return re.sub(r"(?<=\d)\s+(?=(?:[%‰°μΩ×]|(?:m?s|ns|us|ms|min|h|kHz|Hz|GHz|MHz|MPa|kPa|GPa|nm|mm|cm|eV|GB|MB|TB|pp|dB|mV|V|mA|K|mol|mmol|mg|g|m|M|fold)(?![A-Za-z])))", "", clean)
    norm_h, norm_t = canon(haystack), canon(token)
    if not norm_t:
        return True
    left = r"(?<![0-9A-Za-z_.+\-±])" if norm_t[0].isalnum() else r"(?<![0-9.])"
    # A final sentence period is punctuation, whereas the dot in 1.45 is not.
    right = r"(?![0-9A-Za-z_/]|[.]\d)" if norm_t[-1].isalnum() else r"(?![0-9A-Za-z])"
    return bool(re.search(left + re.escape(norm_t) + right, norm_h))


def discover_installed_fonts() -> dict[str, Any]:
    """Return installed font families and best available Latin/CJK font paths."""
    families: set[str] = set()
    font_files: dict[str, str] = {}

    try:
        from matplotlib import font_manager  # type: ignore
        for fe in font_manager.fontManager.ttflist:
            if fe.name:
                families.add(fe.name)
                if fe.fname and Path(fe.fname).is_file():
                    font_files.setdefault(fe.name.lower(), str(fe.fname))
    except Exception:
        pass

    try:
        proc = subprocess.run(
            ["fc-list", ":", "family,file"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                if ":" in line:
                    fpath, fam_blob = line.split(":", 1)
                    fpath = fpath.strip()
                    for fam in fam_blob.split(","):
                        fn = fam.strip()
                        if fn:
                            families.add(fn)
                            if Path(fpath).is_file():
                                font_files.setdefault(fn.lower(), fpath)
    except Exception:
        pass

    os_dirs = [
        Path("C:/Windows/Fonts"),
        Path("/usr/share/fonts"),
        Path("/usr/local/share/fonts"),
        Path.home() / ".fonts",
        Path.home() / ".local/share/fonts",
    ]
    known_file_aliases = {
        "msyh.ttc": "Microsoft YaHei",
        "msyhbd.ttc": "Microsoft YaHei",
        "simhei.ttf": "SimHei",
        "simsun.ttc": "SimSun",
        "deng.ttf": "DengXian",
        "calibri.ttf": "Calibri",
        "arial.ttf": "Arial",
        "segoeui.ttf": "Segoe UI",
        "notosanscjk-regular.ttc": "Noto Sans CJK SC",
        "notosanscjksc-regular.otf": "Noto Sans CJK SC",
        "wqy-microhei.ttc": "WenQuanYi Micro Hei",
        "wqy-zenhei.ttc": "WenQuanYi Zen Hei",
        "dejavusans.ttf": "DejaVu Sans",
        "liberationsans-regular.ttf": "Liberation Sans",
    }
    for d in os_dirs:
        if d.is_dir():
            for fp in d.rglob("*"):
                if fp.is_file() and fp.suffix.lower() in {".ttf", ".ttc", ".otf"}:
                    nl = fp.name.lower()
                    if nl in known_file_aliases:
                        alias = known_file_aliases[nl]
                        families.add(alias)
                        font_files.setdefault(alias.lower(), str(fp))

    fam_lower_map = {f.lower(): f for f in families}

    def _pick_installed(requested: str, fallbacks: list[str], default_name: str) -> tuple[str, bool, str | None]:
        req_clean = (requested or "").strip()
        if req_clean and not req_clean.startswith("+"):
            if req_clean.lower() in fam_lower_map:
                actual = fam_lower_map[req_clean.lower()]
                return actual, False, font_files.get(actual.lower())
        for cand in fallbacks:
            if cand.lower() in fam_lower_map:
                actual = fam_lower_map[cand.lower()]
                return actual, bool(req_clean and req_clean.lower() != actual.lower()), font_files.get(actual.lower())
        return (req_clean or default_name), True, None

    cjk_default, _, cjk_path = _pick_installed("", PREFERRED_CJK_FONTS, "Noto Sans CJK SC")
    latin_default, _, latin_path = _pick_installed("", PREFERRED_LATIN_FONTS, "DejaVu Sans")

    return {
        "installed_count": len(families),
        "sample_families": sorted(families)[:60],
        "family_lookup": fam_lower_map,
        "font_files": font_files,
        "default_cjk": cjk_default,
        "default_cjk_file": cjk_path,
        "default_latin": latin_default,
        "default_latin_file": latin_path,
    }


def resolve_font_pair(theme_fonts: dict[str, str], font_env: dict[str, Any]) -> dict[str, Any]:
    lookup: dict[str, str] = font_env.get("family_lookup", {})
    files: dict[str, str] = font_env.get("font_files", {})

    def _resolve_one(raw_name: str, prefs: list[str], fallback_default: str) -> tuple[str, bool]:
        clean = (raw_name or "").strip()
        if clean and not clean.startswith("+") and clean.lower() in lookup:
            return lookup[clean.lower()], False
        for p in prefs:
            if p.lower() in lookup:
                chosen = lookup[p.lower()]
                return chosen, bool(clean and clean.lower() != chosen.lower())
        return (clean or fallback_default), True

    maj_lat, fb_ml = _resolve_one(theme_fonts.get("major_latin", ""), PREFERRED_LATIN_FONTS, font_env["default_latin"])
    min_lat, fb_nl = _resolve_one(theme_fonts.get("minor_latin", ""), PREFERRED_LATIN_FONTS, font_env["default_latin"])
    maj_ea, fb_me = _resolve_one(theme_fonts.get("major_ea", ""), PREFERRED_CJK_FONTS, font_env["default_cjk"])
    min_ea, fb_ne = _resolve_one(theme_fonts.get("minor_ea", ""), PREFERRED_CJK_FONTS, font_env["default_cjk"])

    substitutions = []
    for role, orig, res, was_fb in [
        ("major_latin", theme_fonts.get("major_latin", ""), maj_lat, fb_ml),
        ("minor_latin", theme_fonts.get("minor_latin", ""), min_lat, fb_nl),
        ("major_ea", theme_fonts.get("major_ea", ""), maj_ea, fb_me),
        ("minor_ea", theme_fonts.get("minor_ea", ""), min_ea, fb_ne),
    ]:
        if was_fb or not orig:
            substitutions.append({
                "role": role,
                "template_declared": orig or "(unset_in_theme)",
                "resolved_installed": res,
                "reason": "template_font_unset" if not orig else "template_font_missing_on_host",
            })

    return {
        "major_latin": maj_lat,
        "minor_latin": min_lat,
        "major_ea": maj_ea,
        "minor_ea": min_ea,
        "major_latin_file": files.get(maj_lat.lower()) or font_env.get("default_latin_file"),
        "minor_latin_file": files.get(min_lat.lower()) or font_env.get("default_latin_file"),
        "major_ea_file": files.get(maj_ea.lower()) or font_env.get("default_cjk_file"),
        "minor_ea_file": files.get(min_ea.lower()) or font_env.get("default_cjk_file"),
        "substitutions": substitutions,
    }


def _extract_color_from_xml_node(
    node: ET.Element | None,
    clr_scheme: dict[str, str] | None = None,
    clr_map: dict[str, str] | None = None,
) -> str | None:
    if node is None:
        return None
    srgb = node.find(".//a:srgbClr", NS)
    if srgb is not None and srgb.attrib.get("val"):
        return "#" + srgb.attrib["val"].upper()
    sys_clr = node.find(".//a:sysClr", NS)
    if sys_clr is not None:
        val = sys_clr.attrib.get("lastClr") or sys_clr.attrib.get("val", "")
        if len(val) == 6 and all(c in "0123456789ABCDEFabcdef" for c in val):
            return "#" + val.upper()
    if clr_scheme:
        sch = node.find(".//a:schemeClr", NS)
        if sch is not None and sch.attrib.get("val"):
            alias_map = clr_map or {"bg1": "lt1", "tx1": "dk1", "bg2": "lt2", "tx2": "dk2"}
            key = sch.attrib["val"]
            mapped = alias_map.get(key, key)
            if mapped in clr_scheme:
                return clr_scheme[mapped]
    return None


def _parse_master_theme(master) -> tuple[dict[str, str], dict[str, str], dict[str, str], str]:
    """Extract `<a:clrScheme>`, `<p:clrMap>`, `<a:fontScheme>`, and theme SHA-256 fingerprint."""
    clr_scheme = {
        "dk1": "#000000",
        "lt1": "#FFFFFF",
        "dk2": "#1F2937",
        "lt2": "#F3F4F6",
        "accent1": "#1D4ED8",
        "accent2": "#0F766E",
        "accent3": "#B45309",
        "accent4": "#6D28D9",
        "accent5": "#BE123C",
        "accent6": "#374151",
    }
    font_scheme = {"major_latin": "", "major_ea": "", "minor_latin": "", "minor_ea": ""}
    clr_map = {"bg1": "lt1", "tx1": "dk1", "bg2": "lt2", "tx2": "dk2"}
    theme_sha16 = ""

    try:
        m_root = ET.fromstring(master._element.xml)
        cm = m_root.find("p:clrMap", NS)
        if cm is not None:
            for k in ("bg1", "tx1", "bg2", "tx2", "accent1", "accent2"):
                if cm.attrib.get(k):
                    clr_map[k] = cm.attrib[k]
    except Exception:
        pass

    theme_blob: bytes | None = None
    for rel in master.part.rels.values():
        if "theme" in rel.reltype:
            theme_blob = rel.target_part.blob
            break

    if theme_blob:
        theme_sha16 = hashlib.sha256(theme_blob).hexdigest()[:16]
        try:
            t_root = ET.fromstring(theme_blob)
            cs = t_root.find(".//a:clrScheme", NS)
            if cs is not None:
                for child in list(cs):
                    tag = child.tag.split("}")[-1]
                    c_hex = _extract_color_from_xml_node(child)
                    if c_hex:
                        clr_scheme[tag] = c_hex
            fs = t_root.find(".//a:fontScheme", NS)
            if fs is not None:
                for kind, prefix in (("a:majorFont", "major"), ("a:minorFont", "minor")):
                    fnode = fs.find(kind, NS)
                    if fnode is not None:
                        lat = fnode.find("a:latin", NS)
                        ea = fnode.find("a:ea", NS)
                        if lat is not None and lat.attrib.get("typeface"):
                            font_scheme[f"{prefix}_latin"] = lat.attrib["typeface"].strip()
                        ea_tf = ea.attrib.get("typeface", "").strip() if ea is not None else ""
                        if not ea_tf:
                            for sf in fnode.findall("a:font", NS):
                                if sf.attrib.get("script") in {"Hans", "Hant", "Jpan"} and sf.attrib.get("typeface"):
                                    ea_tf = sf.attrib["typeface"].strip()
                                    break
                        font_scheme[f"{prefix}_ea"] = ea_tf
        except Exception:
            pass

    return clr_scheme, clr_map, font_scheme, theme_sha16


def _resolve_layout_color_map(layout, master_clr_map: dict[str, str]) -> dict[str, str]:
    """Honor `<p:clrMapOvr><a:overrideClrMapping .../>` on mixed light/dark layouts."""
    eff = dict(master_clr_map)
    try:
        l_root = ET.fromstring(layout._element.xml)
        ovr = l_root.find(".//p:clrMapOvr/a:overrideClrMapping", NS)
        if ovr is not None:
            for k in ("bg1", "tx1", "bg2", "tx2", "accent1", "accent2"):
                if ovr.attrib.get(k):
                    eff[k] = ovr.attrib[k]
    except Exception:
        pass
    return eff


def _detect_effective_background_hex(
    container,
    clr_scheme: dict[str, str],
    clr_map: dict[str, str],
    sw: int,
    sh: int,
) -> str | None:
    try:
        root = ET.fromstring(container._element.xml)
        bg = root.find(".//p:bg", NS)
        if bg is not None:
            c = _extract_color_from_xml_node(bg, clr_scheme, clr_map)
            if c:
                return c
            grad = bg.find(".//a:gradFill", NS)
            if grad is not None:
                stops = [_extract_color_from_xml_node(gs, clr_scheme, clr_map) for gs in grad.findall(".//a:gs", NS)]
                valid_s = [s for s in stops if s]
                if valid_s:
                    # Average RGB across gradient stops instead of blindly trusting stop 0
                    rgbs = [hex_to_rgb(s) for s in valid_s]
                    avg = tuple(sum(x[i] for x in rgbs) // len(rgbs) for i in range(3))
                    return f"#{avg[0]:02X}{avg[1]:02X}{avg[2]:02X}"
    except Exception:
        pass
    for shp in getattr(container, "shapes", []):
        if getattr(shp, "is_placeholder", False):
            continue
        if int(shp.width or 0) >= int(sw * 0.90) and int(shp.height or 0) >= int(sh * 0.85):
            try:
                c2 = _extract_color_from_xml_node(ET.fromstring(shp._element.xml), clr_scheme, clr_map)
                if c2:
                    return c2
            except Exception:
                pass
    return None


def resolve_placeholder_bbox(ph, layout, master, sw: int, sh: int) -> tuple[int, int, int, int]:
    """Resolve `(left, top, width, height)` in EMU across layout -> master inheritance when local xfrm is omitted."""
    l, t, w, h = int(ph.left or 0), int(ph.top or 0), int(ph.width or 0), int(ph.height or 0)
    if w > 0 and h > 0:
        return l, t, w, h
    idx = int(ph.placeholder_format.idx)
    pht = int(ph.placeholder_format.type)
    if layout is not None:
        for lph in layout.placeholders:
            if int(lph.placeholder_format.idx) == idx and int(lph.width or 0) > 0 and int(lph.height or 0) > 0:
                return int(lph.left or 0), int(lph.top or 0), int(lph.width or 0), int(lph.height or 0)
    if master is not None:
        equiv = {pht}
        if pht in {7, 4, 18, 12}:
            equiv.add(2)
        if pht == 3:
            equiv.add(1)
        for mph in master.placeholders:
            if int(mph.placeholder_format.type) in equiv and int(mph.width or 0) > 0 and int(mph.height or 0) > 0:
                return int(mph.left or 0), int(mph.top or 0), int(mph.width or 0), int(mph.height or 0)
    if pht in {1, 3}:
        return int(sw * 0.055), int(sh * 0.045), int(sw * 0.89), int(sh * 0.125)
    if pht in {13, 15, 16}:
        return int(sw * 0.055), int(sh * 0.92), int(sw * 0.30), int(sh * 0.05)
    return int(sw * 0.055), int(sh * 0.20), int(sw * 0.89), int(sh * 0.68)


def _classify_layout_role(name: str, placeholders: list[dict[str, Any]], slide_w: int, slide_h: int) -> str:
    nl = (name or "").lower()
    if "vertical" in nl or "竖排" in nl:
        return "vertical_special"
    ph_types = [p["ph_type"] for p in placeholders]
    body_like = [p for p in placeholders if p["ph_type"] in {"BODY", "OBJECT"}]
    pic_like = [p for p in placeholders if p["ph_type"] in {"PICTURE", "BITMAP"}]

    if "CENTER_TITLE" in ph_types or any(k in nl for k in ("title slide", "封面", "标题幻灯片", "cover")):
        if len(body_like) == 0:
            return "cover"
    if any(k in nl for k in ("section", "节标题", "章节", "过渡", "divider")):
        return "section_header"
    if len(body_like) >= 2:
        sorted_b = sorted(body_like, key=lambda p: p["left_emu"])
        # Require true horizontal rectangle separation (not just x-origin delta!)
        if sorted_b[-1]["left_emu"] >= (sorted_b[0]["left_emu"] + sorted_b[0]["width_emu"] - int(slide_w * 0.02)):
            if any(k in nl for k in ("comparison", "对比", "比较")) or len(body_like) >= 3:
                return "comparison"
            return "two_column"
    if pic_like and body_like:
        return "picture_with_caption"
    if pic_like and not body_like:
        return "picture_focus"
    if len(body_like) == 1 and ("TITLE" in ph_types or "CENTER_TITLE" in ph_types):
        return "title_and_content"
    if ("TITLE" in ph_types) and len(body_like) == 0 and len(pic_like) == 0:
        if "SUBTITLE" in ph_types:
            return "section_header"
        return "title_only"
    if not ph_types or all(t in {"FOOTER", "SLIDE_NUMBER", "DATE", "HEADER"} for t in ph_types):
        return "blank"
    return "title_and_content"


def _compute_safe_content_box_and_obstacles(
    master,
    layout,
    placeholders: list[dict[str, Any]],
    slide_w: int,
    slide_h: int,
) -> tuple[dict[str, int], list[dict[str, Any]], list[str]]:
    """Compute 2D obstacle-aware `safe_content_box` (avoiding top/bottom bars AND left/right sidebars/logos)
    and detect inherited demo textboxes on master/layout."""
    safe_left = int(slide_w * 0.055)
    safe_right = int(slide_w * 0.945)
    header_bottom = int(slide_h * 0.185)
    footer_top = int(slide_h * 0.91)
    obstacles: list[dict[str, Any]] = []
    demo_shapes: list[str] = []

    for p in placeholders:
        if p["ph_type"] in {"TITLE", "CENTER_TITLE"} and p["top_emu"] < int(slide_h * 0.28):
            header_bottom = max(header_bottom, p["top_emu"] + p["height_emu"] + int(slide_h * 0.018))
        elif p["ph_type"] in {"FOOTER", "SLIDE_NUMBER", "DATE"} and p["top_emu"] > int(slide_h * 0.76):
            footer_top = min(footer_top, p["top_emu"] - int(slide_h * 0.012))

    for scope_name, container in (("master", master), ("layout", layout)):
        for shp in container.shapes:
            if getattr(shp, "is_placeholder", False):
                continue
            l, t, w, h = int(shp.left or 0), int(shp.top or 0), int(shp.width or 0), int(shp.height or 0)
            if w <= 0 or h <= 0:
                continue
            # Check for inherited instructional demo textboxes
            if getattr(shp, "has_text_frame", False):
                stxt = shp.text_frame.text.strip().lower()
                if stxt and any(dm in stxt for dm in DEMO_TEXT_MARKERS):
                    demo_shapes.append(f"{scope_name}:{shp.name}")
                    continue
            # Full-bleed or large background decoration should not shrink content box
            if w >= int(slide_w * 0.88) and h >= int(slide_h * 0.80):
                continue
            obstacles.append({"scope": scope_name, "name": shp.name, "box_emu": [l, t, w, h]})
            # Top banner bar
            if t <= int(slide_h * 0.08) and w >= int(slide_w * 0.40) and (t + h) <= int(slide_h * 0.26):
                header_bottom = max(header_bottom, t + h + int(slide_h * 0.015))
            # Bottom bar
            elif t >= int(slide_h * 0.84) and w >= int(slide_w * 0.35):
                footer_top = min(footer_top, t - int(slide_h * 0.012))
            # Left sidebar / vertical logo strip overlapping mid-canvas vertically
            elif l <= int(slide_w * 0.06) and (l + w) <= int(slide_w * 0.22) and (t + h) > int(slide_h * 0.28) and t < int(slide_h * 0.78):
                safe_left = max(safe_left, l + w + int(slide_w * 0.018))
            # Right sidebar / vertical badge overlapping mid-canvas vertically
            elif (l + w) >= int(slide_w * 0.94) and l >= int(slide_w * 0.78) and (t + h) > int(slide_h * 0.28) and t < int(slide_h * 0.78):
                safe_right = min(safe_right, l - int(slide_w * 0.018))

    body_phs = [p for p in placeholders if p["ph_type"] in {"BODY", "OBJECT"} and p["width_emu"] >= int(slide_w * 0.35)]
    if len(body_phs) == 1:
        bp = body_phs[0]
        if bp["left_emu"] >= safe_left and (bp["left_emu"] + bp["width_emu"]) <= safe_right:
            safe_left = bp["left_emu"]
            safe_right = bp["left_emu"] + bp["width_emu"]
        if int(slide_h * 0.14) <= bp["top_emu"] <= int(slide_h * 0.34):
            header_bottom = max(header_bottom, bp["top_emu"])
        if int(slide_h * 0.74) <= (bp["top_emu"] + bp["height_emu"]) <= int(slide_h * 0.95):
            footer_top = min(footer_top, bp["top_emu"] + bp["height_emu"])

    # Guard minimum viable dimensions WITHOUT wiping out sidebar clearance!
    if safe_right - safe_left < int(slide_w * 0.42):
        safe_left = min(safe_left, int(slide_w * 0.12))
        safe_right = max(safe_right, int(slide_w * 0.88))
    if footer_top - header_bottom < int(slide_h * 0.38):
        header_bottom = min(header_bottom, int(slide_h * 0.24))
        footer_top = max(footer_top, int(slide_h * 0.88))

    return (
        {
            "left_emu": safe_left,
            "top_emu": header_bottom,
            "width_emu": max(int(slide_w * 0.42), safe_right - safe_left),
            "height_emu": max(int(slide_h * 0.38), footer_top - header_bottom),
        },
        obstacles,
        demo_shapes,
    )


def inspect_template_pptx(template_path: Path, font_env: dict[str, Any] | None = None) -> dict[str, Any]:
    """Deeply inspect target `.pptx` template across ALL masters and layouts by part identity."""
    font_env = font_env or discover_installed_fonts()
    tpl_bytes = template_path.read_bytes()
    tpl_sha16 = hashlib.sha256(tpl_bytes).hexdigest()[:16]
    prs = Presentation(str(template_path))
    sw = int(prs.slide_width)
    sh = int(prs.slide_height)
    ratio = sw / max(1, sh)
    aspect_label = (
        "16:9" if abs(ratio - 16 / 9) < 0.05
        else ("4:3" if abs(ratio - 4 / 3) < 0.05
              else ("16:10" if abs(ratio - 16 / 10) < 0.05 else f"{ratio:.2f}:1"))
    )

    masters_info = []
    layouts_info = []
    global_idx = 0

    for m_idx, master in enumerate(prs.slide_masters):
        m_partname = str(master.part.partname)
        clr_scheme, clr_map, font_scheme, theme_sha16 = _parse_master_theme(master)
        bg_key = clr_map.get("bg1", "lt1")
        default_bg = clr_scheme.get(bg_key, "#FFFFFF")
        effective_bg = _detect_effective_background_hex(master, clr_scheme, clr_map, sw, sh) or default_bg
        is_dark = relative_luminance(effective_bg) < 0.25
        tx_key = clr_map.get("tx1", "dk1")
        primary_tx = clr_scheme.get(tx_key, "#FFFFFF" if is_dark else "#111827")
        if wcag_contrast_ratio(primary_tx, effective_bg) < 4.5:
            cand_scheme = "lt1" if is_dark else "dk1"
            if wcag_contrast_ratio(clr_scheme.get(cand_scheme, ""), effective_bg) >= 4.5:
                primary_tx = clr_scheme[cand_scheme]
                tx_scheme_key = cand_scheme
            else:
                primary_tx = "#F9FAFB" if is_dark else "#111827"
                tx_scheme_key = ""
        else:
            tx_scheme_key = tx_key

        accent_hex = clr_scheme.get("accent1", "#2563EB")
        accent_scheme_key = "accent1"
        if wcag_contrast_ratio(accent_hex, effective_bg) < 3.0:
            for ak in ("accent2", "accent3", "accent4", "lt2" if is_dark else "dk2"):
                cand_c = clr_scheme.get(ak, accent_hex)
                if wcag_contrast_ratio(cand_c, effective_bg) >= 3.0:
                    accent_hex = cand_c
                    accent_scheme_key = ak
                    break

        resolved_fonts = resolve_font_pair(font_scheme, font_env)
        master_phs = []
        for mph in master.placeholders:
            pht = int(mph.placeholder_format.type)
            ml, mt, mw, mh = resolve_placeholder_bbox(mph, None, master, sw, sh)
            master_phs.append({
                "idx": int(mph.placeholder_format.idx),
                "ph_type_id": pht,
                "ph_type": PH_TYPE_NAMES.get(pht, f"OTHER_{pht}"),
                "left_emu": ml,
                "top_emu": mt,
                "width_emu": mw,
                "height_emu": mh,
            })

        masters_info.append({
            "master_idx": m_idx,
            "master_partname": m_partname,
            "theme_sha256_16": theme_sha16,
            "theme_colors": clr_scheme,
            "color_map": clr_map,
            "effective_bg_hex": effective_bg,
            "is_dark_theme": is_dark,
            "primary_text_hex": primary_tx,
            "primary_text_scheme_key": tx_scheme_key,
            "accent_hex": accent_hex,
            "accent_scheme_key": accent_scheme_key,
            "primary_contrast_ratio": wcag_contrast_ratio(primary_tx, effective_bg),
            "theme_fonts_declared": font_scheme,
            "resolved_fonts": resolved_fonts,
            "master_placeholders": master_phs,
        })

        for l_idx, layout in enumerate(master.slide_layouts):
            l_partname = str(layout.part.partname)
            l_clr_map = _resolve_layout_color_map(layout, clr_map)
            l_default_bg = clr_scheme.get(l_clr_map.get("bg1", "lt1"), effective_bg)
            l_explicit_bg = _detect_effective_background_hex(layout, clr_scheme, l_clr_map, sw, sh)
            l_bg = l_explicit_bg or (l_default_bg if l_clr_map != clr_map else effective_bg)
            l_is_dark = relative_luminance(l_bg) < 0.25
            l_tx_key = l_clr_map.get("tx1", tx_key)
            l_tx_hex = clr_scheme.get(l_tx_key, primary_tx)
            if wcag_contrast_ratio(l_tx_hex, l_bg) < 4.5:
                cand_sk = "lt1" if l_is_dark else "dk1"
                if wcag_contrast_ratio(clr_scheme.get(cand_sk, ""), l_bg) >= 4.5:
                    l_tx_hex = clr_scheme[cand_sk]
                    l_tx_scheme = cand_sk
                else:
                    l_tx_hex = "#F9FAFB" if l_is_dark else "#111827"
                    l_tx_scheme = ""
            else:
                l_tx_scheme = l_tx_key

            l_phs = []
            for ph in layout.placeholders:
                pht = int(ph.placeholder_format.type)
                pl, pt, pw, ph_h = resolve_placeholder_bbox(ph, layout, master, sw, sh)
                l_phs.append({
                    "idx": int(ph.placeholder_format.idx),
                    "ph_type_id": pht,
                    "ph_type": PH_TYPE_NAMES.get(pht, f"OTHER_{pht}"),
                    "name": ph.name,
                    "left_emu": pl,
                    "top_emu": pt,
                    "width_emu": pw,
                    "height_emu": ph_h,
                    "left_pt": round(pl / EMU_PER_PT, 1),
                    "top_pt": round(pt / EMU_PER_PT, 1),
                    "width_pt": round(pw / EMU_PER_PT, 1),
                    "height_pt": round(ph_h / EMU_PER_PT, 1),
                })
            role = _classify_layout_role(layout.name, l_phs, sw, sh)
            safe_box, obstacles, demo_shapes = _compute_safe_content_box_and_obstacles(master, layout, l_phs, sw, sh)
            layouts_info.append({
                "global_layout_idx": global_idx,
                "master_idx": m_idx,
                "master_partname": m_partname,
                "layout_idx": l_idx,
                "layout_partname": l_partname,
                "name": layout.name,
                "role": role,
                "effective_bg_hex": l_bg,
                "is_dark_layout": l_is_dark,
                "primary_text_hex": l_tx_hex,
                "primary_text_scheme_key": l_tx_scheme,
                "contrast_ratio": wcag_contrast_ratio(l_tx_hex, l_bg),
                "placeholders": l_phs,
                "has_footer_ph": any(p["ph_type"] == "FOOTER" for p in l_phs) or any(p["ph_type"] == "FOOTER" for p in master_phs),
                "has_slide_number_ph": any(p["ph_type"] == "SLIDE_NUMBER" for p in l_phs) or any(p["ph_type"] == "SLIDE_NUMBER" for p in master_phs),
                "safe_content_box": safe_box,
                "decorative_obstacles": obstacles,
                "inherited_demo_shapes": demo_shapes,
            })
            global_idx += 1

    sample_footer_hint = ""
    demo_ftr_noise = ("click to", "在此输入", "点击", "footer", "页脚", "sample", "示例", "模板", "lorem", "<#>", "‹#›")
    for sld in prs.slides:
        for ph in sld.placeholders:
            if int(ph.placeholder_format.type) == 15 and ph.text.strip():
                cand_f = ph.text.strip()
                if not any(tok in cand_f.lower() for tok in demo_ftr_noise):
                    sample_footer_hint = cand_f
                    break

    role_map: dict[str, int] = {}
    for li in layouts_info:
        if li["role"] != "vertical_special":
            role_map.setdefault(li["role"], li["global_layout_idx"])

    return {
        "template_path": str(template_path.resolve()),
        "template_sha256_16": tpl_sha16,
        "slide_width_emu": sw,
        "slide_height_emu": sh,
        "slide_width_pt": round(sw / EMU_PER_PT, 1),
        "slide_height_pt": round(sh / EMU_PER_PT, 1),
        "aspect_ratio": aspect_label,
        "existing_sample_slide_count": len(prs.slides),
        "sample_footer_hint": sample_footer_hint,
        "masters": masters_info,
        "layouts": layouts_info,
        "role_to_layout": role_map,
    }


def _inspect_rich_runs(tf, slide_part) -> list[dict[str, Any]]:
    """Extract run-level rich formatting (superscripts, subscripts, bold, italic, hyperlinks)."""
    paras_out: list[dict[str, Any]] = []
    for para in tf.paragraphs:
        raw_p = para.text
        if not raw_p or not raw_p.strip():
            continue
        runs_meta = []
        for run in para.runs:
            rtxt = run.text or ""
            if not rtxt:
                continue
            baseline = 0
            hlink_url = None
            is_bold = bool(run.font.bold) if run.font else False
            is_italic = bool(run.font.italic) if run.font else False
            try:
                r_pr = run._r.find(f"{{{NS['a']}}}rPr")
                if r_pr is not None:
                    if r_pr.attrib.get("baseline"):
                        baseline = int(r_pr.attrib["baseline"])
                    hl = r_pr.find("a:hlinkClick", NS)
                    if hl is not None:
                        rid = hl.attrib.get(f"{{{NS['r']}}}id")
                        if rid and rid in slide_part.rels:
                            rel = slide_part.rels[rid]
                            hlink_url = rel.target_ref if rel.is_external else str(rel.target_part.partname)
            except Exception:
                pass
            runs_meta.append({
                "text": rtxt,
                "bold": is_bold,
                "italic": is_italic,
                "baseline": baseline,
                "hyperlink": hlink_url,
            })
        paras_out.append({
            "text": " ".join(raw_p.strip().split()),
            "level": min(2, max(0, int(para.level or 0))),
            "runs": runs_meta,
            "has_rich_formatting": any(
                rm["baseline"] != 0 or rm["hyperlink"] or rm["italic"] for rm in runs_meta
            ),
        })
    return paras_out


def _extract_native_chart_full_inventory(shp, slide_idx: int, obj_id: str) -> dict[str, Any]:
    """Inspect multi-plot, XY scatter, combo, secondary-axis, blank-vs-zero, error-bar, and workbook details."""
    chart = shp.chart
    c_title = ""
    try:
        if chart.has_title and chart.chart_title.has_text_frame:
            c_title = " ".join(chart.chart_title.text_frame.text.strip().split())
    except Exception:
        pass

    c_xml = ET.fromstring(chart._element.xml)
    plot_area = c_xml.find(".//c:plotArea", NS)
    plot_tags = []
    if plot_area is not None:
        for ch in list(plot_area):
            lt = ch.tag.split("}")[-1]
            if lt.endswith("Chart"):
                plot_tags.append(lt)

    val_axes = c_xml.findall(".//c:valAx", NS)
    err_bars = c_xml.findall(".//c:errBars", NS)
    axis_titles = [
        " ".join("".join(ax_t.itertext()).split())
        for ax_t in c_xml.findall(".//c:title", NS)
        if "".join(ax_t.itertext()).strip()
    ]

    # Parse XML series caches preserving XY scatter X values AND blank vs explicit 0.0 points!
    xml_series_summary = []
    for ser_el in c_xml.findall(".//c:ser", NS):
        tx_el = ser_el.find(".//c:tx", NS)
        sname = " ".join("".join(tx_el.itertext()).split()) if tx_el is not None else "Series"
        x_pts: dict[int, str] = {}
        x_cnt = 0
        x_cache = ser_el.find(".//c:xVal//c:numCache", NS) or ser_el.find(".//c:xVal//c:strCache", NS) or ser_el.find(".//c:cat//c:strCache", NS) or ser_el.find(".//c:cat//c:numCache", NS)
        if x_cache is not None:
            pc = x_cache.find("c:ptCount", NS)
            x_cnt = int(pc.attrib.get("val", "0")) if pc is not None else 0
            for pt in x_cache.findall("c:pt", NS):
                v_el = pt.find("c:v", NS)
                if v_el is not None and v_el.text is not None:
                    x_pts[int(pt.attrib.get("idx", "0"))] = v_el.text

        y_pts: dict[int, float] = {}
        y_cnt = 0
        y_cache = ser_el.find(".//c:yVal//c:numCache", NS) or ser_el.find(".//c:val//c:numCache", NS)
        if y_cache is not None:
            pc = y_cache.find("c:ptCount", NS)
            y_cnt = int(pc.attrib.get("val", "0")) if pc is not None else 0
            for pt in y_cache.findall("c:pt", NS):
                v_el = pt.find("c:v", NS)
                if v_el is not None and v_el.text is not None:
                    try:
                        y_pts[int(pt.attrib.get("idx", "0"))] = float(v_el.text)
                    except ValueError:
                        pass
        n_points = max(x_cnt, y_cnt, (max(y_pts.keys()) + 1) if y_pts else 0)
        ordered_y = [y_pts.get(i, None) for i in range(n_points)]
        ordered_x = [x_pts.get(i, None) for i in range(n_points)] if x_pts else []
        xml_series_summary.append({
            "name": sname,
            "point_count": n_points,
            "blank_indices": [i for i, v in enumerate(ordered_y) if v is None],
            "zero_indices": [i for i, v in enumerate(ordered_y) if v == 0.0],
            "x_values": ordered_x,
            "y_values": ordered_y,
        })

    workbooks = [
        str(r.target_part.partname)
        for r in chart.part.rels.values()
        if not r.is_external and ("embeddings" in str(r.target_part.partname) or "spreadsheet" in str(r.reltype))
    ]

    return {
        "object_id": obj_id,
        "shape_id": int(getattr(shp, "shape_id", 0)),
        "source_slide": slide_idx,
        "name": shp.name,
        "chart_type_id": int(chart.chart_type) if chart.chart_type is not None else 51,
        "chart_type_name": str(chart.chart_type),
        "plot_kinds": plot_tags,
        "is_combo_chart": len(plot_tags) >= 2,
        "has_secondary_axis": len(val_axes) >= 2,
        "has_error_bars": len(err_bars) > 0,
        "title": c_title,
        "axis_titles": axis_titles,
        "series": [
            {
                "name": s["name"],
                "values": s["y_values"],
                "x_values": s["x_values"],
                "blank_indices": s["blank_indices"],
                "zero_indices": s["zero_indices"],
            }
            for s in xml_series_summary
        ],
        "categories": [str(x) for x in (xml_series_summary[0]["x_values"] if xml_series_summary else []) if x is not None],
        "embedded_workbooks": workbooks,
        "orig_bbox_emu": [int(shp.left or 0), int(shp.top or 0), int(shp.width or 0), int(shp.height or 0)],
        "transplant_via_opc": True,
        "editable_migratable": True,
    }


def _inspect_group_hierarchy(grp_shp, slide_idx: int, obj_id: str) -> dict[str, Any]:
    """Inventory nested groups, connectors (`a:stCxn`/`a:endCxn`), and child text without flattening."""
    g_xml = ET.fromstring(grp_shp._element.xml)
    nested_grps = len(g_xml.findall(".//p:grpSp", NS))
    connectors = []
    for cxn in g_xml.findall(".//p:cxnSp", NS):
        cnv = cxn.find(".//p:cNvPr", NS)
        st = cxn.find(".//a:stCxn", NS)
        ed = cxn.find(".//a:endCxn", NS)
        connectors.append({
            "connector_id": int(cnv.attrib.get("id", "0")) if cnv is not None else 0,
            "start_shape_id": int(st.attrib["id"]) if (st is not None and st.attrib.get("id", "").isdigit()) else None,
            "end_shape_id": int(ed.attrib["id"]) if (ed is not None and ed.attrib.get("id", "").isdigit()) else None,
        })
    texts = [
        " ".join(t_el.text.strip().split())
        for t_el in g_xml.findall(".//a:t", NS)
        if t_el.text and t_el.text.strip()
    ]
    gl, gt, gw, gh = int(grp_shp.left or 0), int(grp_shp.top or 0), max(1, int(grp_shp.width or 1)), max(1, int(grp_shp.height or 1))
    return {
        "object_id": obj_id,
        "shape_id": int(getattr(grp_shp, "shape_id", 0)),
        "source_slide": slide_idx,
        "name": grp_shp.name,
        "orig_bbox_emu": [gl, gt, gw, gh],
        "aspect_ratio": round(gw / max(1, gh), 4),
        "nested_subgroup_count": nested_grps,
        "connectors": connectors,
        "texts": texts,
        "transplant_via_opc": True,
    }


def _loose_diagram(slide, page, sw, sh):
    """Find editable non-placeholder nodes in the body and connectors between them.
    Do not absorb the title, background, a caption textbox or a connector to an
    external object. Keep child order so original line crossings remain unchanged.
    """
    pool=[]
    for s in slide.shapes:
        if s.is_placeholder or s.shape_type not in (MSO_SHAPE_TYPE.AUTO_SHAPE,MSO_SHAPE_TYPE.FREEFORM):
            continue
        if int(s.top or 0)<sh*.16 or (s.top or 0)+(s.height or 0)>sh*.93 or (s.width or 0)>sw*.93:
            continue
        if s.has_text_frame and s.text.strip() and s.width and s.height:
            pool.append(s)
    if len(pool)<2:
        return None
    picked={int(s.shape_id) for s in pool}
    left=min(s.left for s in pool)
    top=min(s.top for s in pool)
    right=max(s.left+s.width for s in pool)
    bottom=max(s.top+s.height for s in pool)
    links=[]
    for s in slide.shapes:
        if s.shape_type==MSO_SHAPE_TYPE.LINE:
            refs=[int(v.get("id")) for v in s._element.iter()
                  if v.tag.split("}")[-1] in {"stCxn","endCxn"} and (v.get("id") or "").isdigit()]
            if refs and not set(refs).issubset(picked):
                continue
            if not refs and not (left<=s.left<=s.left+s.width<=right and top<=s.top<=s.top+s.height<=bottom):
                continue
            picked.add(int(s.shape_id))
            links.append({"connector_id":s.shape_id,"endpoints":refs})
        elif s.shape_type==MSO_SHAPE_TYPE.AUTO_SHAPE and not s.is_placeholder and not s.text.strip():
            # Preserve arrow primitives inside the cluster without swallowing a page backdrop.
            if left<=s.left<=s.left+s.width<=right and top<=s.top<=s.top+s.height<=bottom:
                picked.add(int(s.shape_id))
    objects=[s for s in slide.shapes if s.shape_id in picked]
    x=min(s.left for s in objects)
    y=min(s.top for s in objects)
    w=max(1,max(s.left+s.width for s in objects)-x)
    h=max(1,max(s.top+s.height for s in objects)-y)
    return dict(object_id=f"SRC_S{page}_SHP{pool[0].shape_id}_FLOW",shape_id=pool[0].shape_id,
        source_slide=page,name="Editable process",member_shape_ids=[s.shape_id for s in objects],
        orig_bbox_emu=[x,y,w,h],aspect_ratio=w/h,nested_subgroup_count=0,connectors=links,
        texts=[s.text.strip() for s in pool],transplant_via_opc=True)


def inspect_starting_deck(deck_path: Path, media_out_dir: Path) -> dict[str, Any]:
    """Extract an immutable inventory of all slides, stable object IDs, OPC dependencies, rich runs, and notes."""
    media_out_dir.mkdir(parents=True, exist_ok=True)
    deck_bytes = deck_path.read_bytes()
    deck_sha16 = hashlib.sha256(deck_bytes).hexdigest()[:16]
    prs = Presentation(str(deck_path))
    sw = int(prs.slide_width)
    sh = int(prs.slide_height)
    slides_extracted: list[dict[str, Any]] = []
    object_catalog: dict[str, dict[str, Any]] = {}
    extraction_errors: list[dict[str, Any]] = []
    defects_summary = {
        "out_of_bounds_shapes": 0,
        "tiny_font_shapes_lt_12pt": 0,
        "distorted_images_gt_2pct": 0,
        "masters_used": set(),
    }
    r_ns_prefix = f"{{{NS['r']}}}"

    for idx, sld in enumerate(prs.slides, start=1):
        master_id = str(sld.slide_layout.slide_master.part.partname)
        defects_summary["masters_used"].add(master_id)
        notes_parts: list[str] = []
        try:
            if sld.has_notes_slide:
                ns = sld.notes_slide
                if ns.notes_text_frame and ns.notes_text_frame.text.strip():
                    notes_parts.append(ns.notes_text_frame.text.strip())
                for nshp in ns.shapes:
                    if getattr(nshp, "is_placeholder", False) and int(nshp.placeholder_format.type) in {12, 13, 15, 16}:
                        continue
                    if getattr(nshp, "has_text_frame", False):
                        nt = nshp.text_frame.text.strip()
                        if nt and nt not in notes_parts:
                            notes_parts.append(nt)
        except Exception:
            pass

        bkt: dict[str, Any] = {
            "slide_number": idx,
            "slide_id": int(getattr(sld, "slide_id", idx)),
            "orig_layout_name": sld.slide_layout.name,
            "title": "",
            "title_shape_id": None,
            "title_runs": [],
            "subtitle": "",
            "subtitle_shape_id": None,
            "subtitle_runs": [],
            "bullets": [],
            "body_placeholder_shape_ids": [],
            "tables": [],
            "charts": [],
            "diagram_groups": [],
            "smartart_or_ole": [],
            "images": [],
            "object_ids": [],
            "unsupported_objects": [],
            "speaker_notes": "\n".join(notes_parts).strip(),
            "footer_text": "",
            "defects": [],
        }

        flow=_loose_diagram(sld,idx,sw,sh)
        members=set()
        if flow:
            members=set(flow["member_shape_ids"])
            bkt["diagram_groups"].append(flow)
            bkt["object_ids"].append(flow["object_id"])
            object_catalog[flow["object_id"]]={"kind":"diagram_group","slide":idx,
                "shape_id":flow["shape_id"],"name":flow["name"],"member_shape_ids":flow["member_shape_ids"]}
        for shp_i, shp in enumerate(sld.shapes):
            shp_id = int(getattr(shp, "shape_id", shp_i + 1))
            if shp_id in members:
                continue
            obj_id = f"SRC_S{idx}_SHP{shp_id}"
            l, t, w, h = int(shp.left or 0), int(shp.top or 0), int(shp.width or 0), int(shp.height or 0)
            if l < -EMU_PER_PT or t < -EMU_PER_PT or (l + w) > sw + EMU_PER_PT or (t + h) > sh + EMU_PER_PT:
                bkt["defects"].append(f"shape_out_of_bounds:{shp.name}")
                defects_summary["out_of_bounds_shapes"] += 1

            is_ph = getattr(shp, "is_placeholder", False)
            pht = int(shp.placeholder_format.type) if is_ph else 0

            if shp.shape_type == MSO_SHAPE_TYPE.GROUP:
                grp_spec = _inspect_group_hierarchy(shp, idx, obj_id)
                bkt["diagram_groups"].append(grp_spec)
                bkt["object_ids"].append(obj_id)
                object_catalog[obj_id] = {"kind": "diagram_group", "slide": idx, "shape_id": shp_id, "name": shp.name}
                continue

            if getattr(shp, "has_chart", False):
                try:
                    c_spec = _extract_native_chart_full_inventory(shp, idx, obj_id)
                    bkt["charts"].append(c_spec)
                    bkt["object_ids"].append(obj_id)
                    object_catalog[obj_id] = {"kind": "native_chart", "slide": idx, "shape_id": shp_id, "name": shp.name}
                except Exception as exc:
                    extraction_errors.append({"object_id": obj_id, "slide": idx, "error": str(exc)})
                    bkt["unsupported_objects"].append({"object_id": obj_id, "shape_id": shp_id, "name": shp.name, "kind": "chart_error", "detail": str(exc)})
                continue

            if shp.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(shp, "image"):
                try:
                    blob = shp.image.blob
                    ext = (shp.image.ext or "png").lower().lstrip(".")
                    sha = hashlib.sha256(blob).hexdigest()[:12]
                    with Image.open(io.BytesIO(blob)) as im:
                        px_w, px_h = im.size
                        save_ext = "png" if ext not in {"png", "jpg", "jpeg"} else ext
                        out_img = media_out_dir / f"deck_s{idx:02d}_img{len(bkt['images']) + 1}_{sha}.{save_ext}"
                        if save_ext == "png":
                            im.save(out_img, format="PNG")
                        else:
                            out_img.write_bytes(blob)

                    crop_l = float(getattr(shp, "crop_left", 0.0) or 0.0)
                    crop_t = float(getattr(shp, "crop_top", 0.0) or 0.0)
                    crop_r = float(getattr(shp, "crop_right", 0.0) or 0.0)
                    crop_b = float(getattr(shp, "crop_bottom", 0.0) or 0.0)
                    rot_deg = float(getattr(shp, "rotation", 0.0) or 0.0)
                    has_svg = ("svgBlip" in shp._element.xml)

                    vis_w = max(1.0, px_w * max(0.05, 1.0 - crop_l - crop_r))
                    vis_h = max(1.0, px_h * max(0.05, 1.0 - crop_t - crop_b))
                    true_ar = vis_w / vis_h
                    disp_ar = w / max(1, h) if h > 0 else true_ar
                    ar_delta = abs(disp_ar - true_ar) / max(1e-6, true_ar)
                    is_distorted = ar_delta > 0.02
                    if is_distorted:
                        bkt["defects"].append(f"image_aspect_distortion:{ar_delta:.1%}")
                        defects_summary["distorted_images_gt_2pct"] += 1

                    bkt["images"].append({
                        "object_id": obj_id,
                        "shape_id": shp_id,
                        "source_slide": idx,
                        "path": str(out_img.resolve()),
                        "px_width": px_w,
                        "px_height": px_h,
                        "orig_aspect_ratio": round(px_w / max(1, px_h), 4),
                        "true_cropped_aspect_ratio": round(true_ar, 4),
                        "displayed_aspect_ratio": round(disp_ar, 4),
                        "aspect_delta": round(ar_delta, 4),
                        "is_distorted": is_distorted,
                        "rotation_deg": round(rot_deg, 2),
                        "has_svg_vector": has_svg,
                        "crop": {
                            "left": round(crop_l, 4),
                            "top": round(crop_t, 4),
                            "right": round(crop_r, 4),
                            "bottom": round(crop_b, 4),
                        },
                        "orig_bbox_emu": [l, t, w, h],
                        "sha256_12": sha,
                        "transplant_via_opc": True,
                    })
                    bkt["object_ids"].append(obj_id)
                    object_catalog[obj_id] = {"kind": "picture", "slide": idx, "shape_id": shp_id, "name": shp.name}
                except Exception as exc:
                    extraction_errors.append({"object_id": obj_id, "slide": idx, "error": str(exc)})
                    bkt["unsupported_objects"].append({"object_id": obj_id, "shape_id": shp_id, "name": shp.name, "kind": "unreadable_picture", "detail": str(exc)})
                continue

            if getattr(shp, "has_table", False):
                rows_data = []
                merges = []
                tbl = shp.table
                total_col_w = max(1, sum(int(col.width or 1) for col in tbl.columns))
                col_ratios = [round(int(col.width or 1) / total_col_w, 4) for col in tbl.columns]
                has_rich_cells = False
                for r_idx, row in enumerate(tbl.rows):
                    r_vals = []
                    for c_idx, cell in enumerate(row.cells):
                        if getattr(cell, "is_merge_origin", False):
                            rs = int(getattr(cell, "span_height", 1) or 1)
                            cs = int(getattr(cell, "span_width", 1) or 1)
                            if rs > 1 or cs > 1:
                                merges.append({"row": r_idx, "col": c_idx, "row_span": rs, "col_span": cs})
                        if getattr(cell, "is_spanned", False):
                            r_vals.append("")
                        else:
                            r_vals.append(" ".join(cell.text.strip().split()))
                            if any(rp["has_rich_formatting"] for rp in _inspect_rich_runs(cell.text_frame, sld.part)):
                                has_rich_cells = True
                    rows_data.append(r_vals)
                if rows_data:
                    bkt["tables"].append({
                        "object_id": obj_id,
                        "shape_id": shp_id,
                        "source_slide": idx,
                        "rows": rows_data,
                        "merges": merges,
                        "col_ratios": col_ratios,
                        "has_rich_cells": has_rich_cells,
                        "orig_bbox_emu": [l, t, w, h],
                        "transplant_via_opc": True,
                    })
                    bkt["object_ids"].append(obj_id)
                    object_catalog[obj_id] = {"kind": "table", "slide": idx, "shape_id": shp_id, "name": shp.name}
                continue

            if getattr(shp, "has_text_frame", False):
                tf = shp.text_frame
                raw_txt = tf.text.strip()
                if not raw_txt:
                    continue
                min_pt = None
                for para in tf.paragraphs:
                    if para.font and para.font.size:
                        min_pt = para.font.size.pt if min_pt is None else min(min_pt, para.font.size.pt)
                    for run in para.runs:
                        if run.font and run.font.size:
                            min_pt = run.font.size.pt if min_pt is None else min(min_pt, run.font.size.pt)
                if min_pt is not None and min_pt < 12.0 and pht not in {13, 15, 16}:
                    bkt["defects"].append(f"tiny_font_{min_pt:.1f}pt")
                    defects_summary["tiny_font_shapes_lt_12pt"] += 1

                rich_paras = _inspect_rich_runs(tf, sld.part)
                if pht in {1, 3} or (not bkt["title"] and t < int(sh * 0.22) and len(raw_txt) <= 180):
                    if not bkt["title"]:
                        bkt["title"] = " ".join(raw_txt.split())
                        bkt["title_shape_id"] = shp_id
                        bkt["title_runs"] = rich_paras
                        continue
                if pht in {13, 15, 16}:
                    if pht == 15:
                        bkt["footer_text"] = raw_txt
                    continue
                if pht == 4 and not bkt["subtitle"]:
                    bkt["subtitle"] = " ".join(raw_txt.split())
                    bkt["subtitle_shape_id"] = shp_id
                    bkt["subtitle_runs"] = rich_paras
                    continue

                bkt["body_placeholder_shape_ids"].append(shp_id)
                for rp in rich_paras:
                    bkt["bullets"].append({
                        "text": rp["text"],
                        "level": rp["level"],
                        "runs": rp["runs"],
                        "has_rich_formatting": rp["has_rich_formatting"],
                        "source_shape_id": shp_id,
                    })
                continue

            # Relationship-backed SmartArt / OLE / Media / Custom GraphicFrame (even with zero inline <a:t>!)
            xml_el = ET.fromstring(shp._element.xml)
            rel_ids_found = []
            for node in xml_el.iter():
                for attr_k, attr_v in node.attrib.items():
                    if attr_k.startswith(r_ns_prefix) and attr_v in sld.part.rels:
                        rel_ids_found.append(attr_v)
            inline_texts = [el.text.strip() for el in xml_el.findall(".//a:t", NS) if el.text and el.text.strip()]
            if rel_ids_found or inline_texts:
                kind_lbl = "smartart_diagram" if "diagram" in shp._element.xml else ("ole_object" if "oleObj" in shp._element.xml else "custom_graphic_frame")
                bkt["smartart_or_ole"].append({
                    "object_id": obj_id,
                    "shape_id": shp_id,
                    "source_slide": idx,
                    "name": shp.name,
                    "kind": kind_lbl,
                    "rel_count": len(rel_ids_found),
                    "inline_texts": inline_texts,
                    "orig_bbox_emu": [l, t, w, h],
                    "transplant_via_opc": True,
                })
                bkt["object_ids"].append(obj_id)
                object_catalog[obj_id] = {"kind": kind_lbl, "slide": idx, "shape_id": shp_id, "name": shp.name}

        if not bkt["title"]:
            bkt["title"] = f"Slide {idx}" if not bkt["bullets"] else bkt["bullets"][0]["text"][:72]
        slides_extracted.append(bkt)

    return {
        "deck_path": str(deck_path.resolve()),
        "deck_sha256_16": deck_sha16,
        "slide_width_emu": sw,
        "slide_height_emu": sh,
        "aspect_ratio": "16:9" if abs(sw / max(1, sh) - 16 / 9) < 0.05 else ("4:3" if abs(sw / max(1, sh) - 4 / 3) < 0.05 else f"{sw/max(1,sh):.2f}:1"),
        "slide_count": len(slides_extracted),
        "slides": slides_extracted,
        "object_catalog": object_catalog,
        "extraction_errors": extraction_errors,
        "baseline_defects": {
            "out_of_bounds_shapes": defects_summary["out_of_bounds_shapes"],
            "tiny_font_shapes_lt_12pt": defects_summary["tiny_font_shapes_lt_12pt"],
            "distorted_images_gt_2pct": defects_summary["distorted_images_gt_2pct"],
            "distinct_masters_count": len(defects_summary["masters_used"]),
        },
    }


def normalize_figure_asset(fig_path: Path, norm_dir: Path, page_index: int = 0) -> dict[str, Any]:
    """Normalize raster or vector (`.svg`/`.pdf`) figure into high-res 300-DPI `.png`."""
    norm_dir.mkdir(parents=True, exist_ok=True)
    ext = fig_path.suffix.lower()
    raw_bytes = fig_path.read_bytes()
    sha = hashlib.sha256(raw_bytes).hexdigest()[:12]

    if ext in {".pdf", ".svg"}:
        fitz = _import_pymupdf()
        doc = fitz.open(str(fig_path))
        p_idx = max(0, min(len(doc) - 1, page_index))
        page = doc[p_idx]
        pix = page.get_pixmap(dpi=300, alpha=False)
        out_png = norm_dir / f"{fig_path.stem}_p{p_idx + 1}_{sha}_300dpi.png"
        pix.save(str(out_png))
        px_w, px_h = pix.width, pix.height
        total_pages = len(doc)
        doc.close()
        return {
            "source_path": str(fig_path.resolve()),
            "embed_path": str(out_png.resolve()),
            "is_vector_source": True,
            "source_format": ext.lstrip("."),
            "page_selected": p_idx + 1,
            "source_page_count": total_pages,
            "px_width": px_w,
            "px_height": px_h,
            "aspect_ratio": round(px_w / max(1, px_h), 4),
            "sha256_12": sha,
        }

    with Image.open(fig_path) as im:
        px_w, px_h = im.size
        if ext in {".png", ".jpg", ".jpeg"}:
            embed_p = fig_path.resolve()
        else:
            embed_p = (norm_dir / f"{fig_path.stem}_{sha}.png").resolve()
            im.convert("RGBA" if im.mode in ("RGBA", "LA") else "RGB").save(embed_p, format="PNG")
    return {
        "source_path": str(fig_path.resolve()),
        "embed_path": str(embed_p),
        "is_vector_source": False,
        "source_format": ext.lstrip("."),
        "page_selected": 1,
        "source_page_count": 1,
        "px_width": px_w,
        "px_height": px_h,
        "aspect_ratio": round(px_w / max(1, px_h), 4),
        "sha256_12": sha,
    }


def _sort_pdf_blocks_two_column(raw_blocks: list[Any], page_width: float) -> list[Any]:
    """Order two-column academic PDF text blocks cleanly without interleaving left and right columns."""
    text_blks = [b for b in raw_blocks if (len(b) < 7 or int(b[6]) == 0) and str(b[4] or "").strip()]
    if len(text_blks) <= 2:
        return sorted(text_blks, key=lambda b: (float(b[1]), float(b[0])))

    mid_x = page_width * 0.50
    left_c = [b for b in text_blks if float(b[2]) <= mid_x + 14.0]
    right_c = [b for b in text_blks if float(b[0]) >= mid_x - 14.0 and b not in left_c]
    # A full-width abstract or table interrupts the two columns. Read both
    # columns above each separator, then the separator, then the next band.
    if len(left_c) >= 2 and len(right_c) >= 2:
        spans = sorted((b for b in text_blks if b not in left_c and b not in right_c), key=lambda b: b[1])
        bands = [[] for _ in range(len(spans) + 1)]
        for side, column in enumerate((left_c, right_c)):
            for block in sorted(column, key=lambda x: (x[1], x[0])):
                i = sum(1 for sep in spans if sep[1] < block[1])
                bands[i].append(block)
        ordered = []
        for i, band in enumerate(bands):
            ordered.extend(band)
            if i < len(spans):
                ordered.append(spans[i])
        return ordered

    return sorted(text_blks, key=lambda b: (round(float(b[1]) / 6.0), float(b[0])))


def _cluster_visual_rects(rects: list[tuple[float, float, float, float]], gap_pt: float = 18.0) -> list[tuple[float, float, float, float]]:
    """Spatially cluster vector/raster primitives into distinct figure islands so two figures on one page stay separate."""
    clusters = list(rects)
    changed = True
    while changed:
        changed = False
        out: list[tuple[float, float, float, float]] = []
        used = [False] * len(clusters)
        for i in range(len(clusters)):
            if used[i]:
                continue
            ax0, ay0, ax1, ay1 = clusters[i]
            for j in range(i + 1, len(clusters)):
                if used[j]:
                    continue
                bx0, by0, bx1, by1 = clusters[j]
                if not (bx0 > ax1 + gap_pt or bx1 < ax0 - gap_pt or by0 > ay1 + gap_pt or by1 < ay0 - gap_pt):
                    ax0, ay0 = min(ax0, bx0), min(ay0, by0)
                    ax1, ay1 = max(ax1, bx1), max(ay1, by1)
                    used[j] = True
                    changed = True
            out.append((ax0, ay0, ax1, ay1))
        clusters = out
    return clusters


def _extract_caption_fenced_pdf_figures(
    page,
    pdf_p: Path,
    p_num: int,
    page_fig_captions: list[dict[str, Any]],
    norm_dir: Path,
) -> list[dict[str, Any]]:
    """Crop every figure on `page` spatially around its `Figure N` caption, ignoring unrelated header logos."""
    fitz = _import_pymupdf()
    pw, ph = float(page.rect.width), float(page.rect.height)
    prim_rects: list[tuple[float, float, float, float]] = []

    # 1. Collect placed raster image boxes via get_image_info (filtering tiny icons & top-corner logos)
    try:
        for im_info in page.get_image_info(xrefs=True):
            bb = im_info.get("bbox")
            if not bb or len(bb) < 4:
                continue
            x0, y0, x1, y1 = float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3])
            bw, bh = x1 - x0, y1 - y0
            if bw < 65.0 or bh < 42.0:
                continue
            # Filter small top/bottom margin institutional corner logos when unrelated to captions
            if bw < 110.0 and bh < 95.0 and (y1 < 85.0 or y0 > ph - 75.0):
                continue
            prim_rects.append((x0, y0, x1, y1))
    except Exception:
        pass

    # 2. Collect vector drawing primitives (never suppressed by rasters on the same page!)
    try:
        for d in page.get_drawings():
            r = d.get("rect")
            if r and r.width > 3.0 and r.height > 3.0 and not (r.width > pw * 0.92 and r.height > ph * 0.92):
                # Ignore thin horizontal page header/footer rules
                if r.height < 4.0 and (r.y1 < 55.0 or r.y0 > ph - 55.0):
                    continue
                prim_rects.append((float(r.x0), float(r.y0), float(r.x1), float(r.y1)))
    except Exception:
        pass

    islands = [
        c for c in _cluster_visual_rects(prim_rects, gap_pt=20.0)
        if (c[2] - c[0]) >= pw * 0.16 and (c[3] - c[1]) >= 42.0
    ]

    results: list[dict[str, Any]] = []
    used_islands: set[int] = set()

    # Sort captions top-to-bottom for clean vertical fencing
    sorted_caps = sorted(page_fig_captions, key=lambda c: c.get("bbox", [0, 0, 0, 0])[1])
    for c_i, fc in enumerate(sorted_caps):
        cb = fc.get("bbox", [pw * 0.08, ph * 0.5, pw * 0.92, ph * 0.55])
        cx0, cy0, cx1, cy1 = float(cb[0]), float(cb[1]), float(cb[2]), float(cb[3])
        prev_cap_y1 = float(sorted_caps[c_i - 1]["bbox"][3]) + 4.0 if c_i > 0 else 28.0
        next_cap_y0 = float(sorted_caps[c_i + 1]["bbox"][1]) - 4.0 if (c_i + 1) < len(sorted_caps) else ph - 24.0

        # Prefer visual island(s) directly above caption within horizontal column overlap & vertical fence
        best_idx = None
        best_dist = 1e9
        for i_idx, (ix0, iy0, ix1, iy1) in enumerate(islands):
            if i_idx in used_islands:
                continue
            h_overlap = min(cx1 + 40.0, ix1) - max(cx0 - 40.0, ix0)
            if h_overlap <= 0:
                continue
            if iy1 <= cy0 + 14.0 and iy0 >= prev_cap_y1 - 10.0:
                dist = cy0 - iy1
                if dist < best_dist:
                    best_dist = dist
                    best_idx = i_idx
            elif iy0 >= cy1 - 8.0 and iy1 <= next_cap_y0 + 10.0:
                dist = (iy0 - cy1) + 45.0
                if dist < best_dist:
                    best_dist = dist
                    best_idx = i_idx

        if best_idx is not None:
            used_islands.add(best_idx)
            ix0, iy0, ix1, iy1 = islands[best_idx]
            # Expand padding slightly to keep tick numbers, axis labels, and multi-panel (a)/(b) tags intact
            crop_r = fitz.Rect(
                max(8.0, ix0 - 16.0),
                max(prev_cap_y1, iy0 - 14.0),
                min(pw - 8.0, ix1 + 16.0),
                min(cy0 - 1.0 if iy1 <= cy0 + 14.0 else next_cap_y0, iy1 + 22.0),
            )
        else:
            crop_r = fitz.Rect(
                max(18.0, cx0 - 12.0),
                max(prev_cap_y1, cy0 - ph * 0.30),
                min(pw - 18.0, cx1 + 12.0),
                max(prev_cap_y1 + 48.0, cy0 - 2.0),
            )

        if crop_r.width >= 80.0 and crop_r.height >= 45.0:
            pix = page.get_pixmap(dpi=300, clip=crop_r, alpha=False)
            safe_id = re.sub(r"[^A-Za-z0-9_\-]", "_", fc["id"])
            out_p = norm_dir / f"{pdf_p.stem}_p{p_num}_{safe_id}_300dpi.png"
            pix.save(str(out_p))
            sha = hashlib.sha256(out_p.read_bytes()).hexdigest()[:12]
            stable_fig_id = f"FIG_{pdf_p.stem}_p{p_num}_{safe_id}"
            results.append({
                "evidence_id": stable_fig_id,
                "source_figure_id": fc["id"],
                "figure_num_exact": str(fc["num"]),
                "source_file": pdf_p.name,
                "source_path": f"{pdf_p.resolve()}#page={p_num}",
                "embed_path": str(out_p.resolve()),
                "is_vector_source": True,
                "source_format": "pdf_caption_fenced_crop",
                "px_width": pix.width,
                "px_height": pix.height,
                "aspect_ratio": round(pix.width / max(1, pix.height), 4),
                "bbox_pt": [round(crop_r.x0, 1), round(crop_r.y0, 1), round(crop_r.x1, 1), round(crop_r.y1, 1)],
                "sha256_12": sha,
                "caption_hint": fc["caption"],
                "locator": fc["locator"],
                "page": p_num,
                "verified_status": "verified_caption_crop" if best_idx is not None else "candidate_fallback_crop",
            })

    return results


def _extract_pdf_page_tables(
    page,
    pdf_p: Path,
    p_num: int,
    page_tbl_captions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Extract verified structured table cells from `page` via PyMuPDF `find_tables()`."""
    extracted: list[dict[str, Any]] = []
    if not hasattr(page, "find_tables"):
        return extracted
    try:
        finder = page.find_tables()
        found_tables = getattr(finder, "tables", []) or []
    except Exception:
        found_tables = []

    sorted_tcaps = sorted(page_tbl_captions, key=lambda c: c.get("bbox", [0, 0, 0, 0])[1])
    used_caps: set[int] = set()

    for t_ord, ft in enumerate(found_tables, start=1):
        try:
            raw_rows = ft.extract()
        except Exception:
            continue
        if not raw_rows or len(raw_rows) < 2:
            continue
        clean_rows: list[list[str]] = []
        for r in raw_rows:
            cr = [" ".join(str(cell or "").split()) for cell in r]
            if any(cr):
                clean_rows.append(cr)
        if len(clean_rows) < 2 or max(len(r) for r in clean_rows) < 2:
            continue

        tb_bbox = [round(float(v), 1) for v in ft.bbox]
        matched_cap = None
        for ci, tc in enumerate(sorted_tcaps):
            if ci in used_caps:
                continue
            cy = float(tc.get("bbox", [0, 0, 0, 0])[1])
            if abs(cy - tb_bbox[1]) < 160.0 or abs(cy - tb_bbox[3]) < 120.0:
                matched_cap = tc
                used_caps.add(ci)
                break
        if matched_cap is None and len(sorted_tcaps) == 1 and 0 not in used_caps:
            matched_cap = sorted_tcaps[0]
            used_caps.add(0)

        t_id_str = matched_cap["id"] if matched_cap else f"Table p{p_num}_{t_ord}"
        safe_tid = re.sub(r"[^A-Za-z0-9_\-]", "_", t_id_str)
        stable_tid = f"TBL_{pdf_p.stem}_p{p_num}_{safe_tid}"
        header_blob = " ".join(clean_rows[0])
        extracted.append({
            "evidence_id": stable_tid,
            "source_table_id": t_id_str,
            "table_num_exact": str(matched_cap["num"]) if matched_cap else str(t_ord),
            "source_file": pdf_p.name,
            "page": p_num,
            "bbox_pt": tb_bbox,
            "caption": matched_cap["caption"] if matched_cap else "",
            "locator": matched_cap["locator"] if matched_cap else f"{pdf_p.name} p.{p_num} ({t_id_str})",
            "headers": clean_rows[0],
            "header_units": extract_quantitative_tokens(header_blob),
            "rows": clean_rows,
            "verified_status": "verified_pdf_table" if matched_cap else "candidate_pdf_table",
        })
    return extracted


def _parse_markdown_tables(raw_text: str, source_file: str, captions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Extract Markdown pipe tables (`| col1 | col2 |`) preserving exact row values and header units."""
    lines = raw_text.splitlines()
    tables_out: list[dict[str, Any]] = []
    i = 0
    t_ord = 0
    tbl_caps = [c for c in captions if c["source_file"] == source_file and c["kind"] == "table"]
    while i < len(lines):
        ln = lines[i].strip()
        if ln.startswith("|") and ln.endswith("|") and ln.count("|") >= 3:
            start_ln = i + 1
            block = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                row_s = lines[i].strip().strip("|")
                cells = [" ".join(c.strip().split()) for c in row_s.split("|")]
                # Skip separator row |---|---|
                if not all(re.match(r"^:?-{2,}:?$", c or "---") for c in cells):
                    block.append(cells)
                i += 1
            if len(block) >= 2:
                t_ord += 1
                mc = tbl_caps[t_ord - 1] if t_ord <= len(tbl_caps) else None
                tid = mc["id"] if mc else f"Table {t_ord}"
                tables_out.append({
                    "evidence_id": f"TBL_{Path(source_file).stem}_L{start_ln}_{tid.replace(' ', '_')}",
                    "source_table_id": tid,
                    "table_num_exact": str(mc["num"]) if mc else str(t_ord),
                    "source_file": source_file,
                    "page": 1,
                    "line": start_ln,
                    "caption": mc["caption"] if mc else "",
                    "locator": f"{source_file}:L{start_ln} ({tid})",
                    "headers": block[0],
                    "rows": block,
                    "verified_status": "verified_markdown_table",
                })
            continue
        i += 1
    return tables_out


def inspect_paper_sources(
    pdf_paths: list[Path],
    text_paths: list[Path],
    figure_paths: list[Path],
    work_dir: Path,
) -> dict[str, Any]:
    """Extract paged source index (`paragraphs`, `figures`, `tables`, `quant_assertions`) with stable IDs."""
    norm_dir = work_dir / "normalized_figures"
    norm_dir.mkdir(parents=True, exist_ok=True)

    pages_records: list[dict[str, Any]] = []
    sections: list[dict[str, Any]] = []
    captions: list[dict[str, Any]] = []
    extracted_figures: list[dict[str, Any]] = []
    extracted_tables: list[dict[str, Any]] = []
    source_index_paragraphs: list[dict[str, Any]] = []
    extraction_errors: list[dict[str, Any]] = []
    paper_title = ""
    paper_authors = ""

    standalone_figs_raw: list[dict[str, Any]] = []
    for fig_p in figure_paths:
        if fig_p.is_file():
            try:
                info = normalize_figure_asset(fig_p, norm_dir)
                m_num = re.search(r"(?:fig(?:ure)?|图)[_\-\s]*(S?\d+[A-Za-z]?)(?![0-9A-Za-z])", fig_p.stem, re.IGNORECASE)
                exact_hint = m_num.group(1) if m_num else None
                info["figure_num_exact"] = exact_hint
                info["evidence_id"] = f"FIG_asset_{re.sub(r'[^A-Za-z0-9_]', '_', fig_p.stem)}"
                info["source_figure_id"] = f"Figure {exact_hint}" if exact_hint else fig_p.stem
                info["source_file"] = fig_p.name
                info["locator"] = f"Asset {fig_p.name}"
                info["verified_status"] = "verified_standalone_asset"
                standalone_figs_raw.append(info)
            except Exception as exc:
                extraction_errors.append({"file": str(fig_p), "error": str(exc)})

    fitz = _import_pymupdf()
    for pdf_p in pdf_paths:
        if not pdf_p.is_file():
            continue
        try:
            doc = fitz.open(str(pdf_p))
        except Exception as exc:
            extraction_errors.append({"file": str(pdf_p), "error": f"PDF open failed: {exc}"})
            continue
        if getattr(doc, "is_encrypted", False):
            extraction_errors.append({"file": str(pdf_p), "error": "encrypted_pdf_unreadable"})
            doc.close()
            continue

        cur_sec = {"heading": "Overview", "role": "overview", "source_file": pdf_p.name, "page": 1, "locator": f"{pdf_p.name} p.1", "paragraphs": []}
        for pno in range(len(doc)):
            page = doc[pno]
            p_num = pno + 1
            pw = float(page.rect.width)
            ordered_blks = _sort_pdf_blocks_two_column(page.get_text("blocks") or [], pw)
            page_lines_with_bbox: list[tuple[str, list[float]]] = []
            full_page_text_parts: list[str] = []

            for blk in ordered_blks:
                bb = [round(float(blk[0]), 1), round(float(blk[1]), 1), round(float(blk[2]), 1), round(float(blk[3]), 1)]
                btxt = str(blk[4] or "").strip()
                if not btxt:
                    continue
                sub_lines = [sl.strip() for sl in btxt.splitlines() if sl.strip()]
                buf_para = ""
                for sl in sub_lines:
                    m_fc = FIG_CAPTION_RE.match(sl)
                    m_tc = TBL_CAPTION_RE.match(sl)
                    is_true_fc = bool(m_fc and not PROSE_VERB_START_RE.match(m_fc.group(2).strip()))
                    is_true_tc = bool(m_tc and not PROSE_VERB_START_RE.match(m_tc.group(2).strip()))
                    if (is_true_fc or is_true_tc) and re.search(r"\b(?:in|see|from|of|to|and|per|on|as|by|the|with|for|at)$", buf_para, re.I):
                        is_true_fc = is_true_tc = False
                    if is_true_fc or is_true_tc or (HEADING_RE.match(sl) and len(sl) <= 95):
                        if buf_para:
                            page_lines_with_bbox.append((buf_para, bb))
                            buf_para = ""
                        if is_true_fc or is_true_tc:
                            # A caption often wraps: retain all its conditions and units
                            # until the next heading/caption or the PDF block boundary.
                            buf_para = sl
                        else:
                            page_lines_with_bbox.append((sl, bb))
                    else:
                        if not buf_para:
                            buf_para = sl
                        elif buf_para.endswith("-") and sl[:1].islower():
                            buf_para = buf_para[:-1] + sl
                        else:
                            sep = "" if (buf_para[-1:] > "\u2e80" and sl[:1] > "\u2e80") else " "
                            buf_para = buf_para + sep + sl
                if buf_para:
                    page_lines_with_bbox.append((buf_para, bb))

            page_fig_caps: list[dict[str, Any]] = []
            page_tbl_caps: list[dict[str, Any]] = []

            if p_num == 1 and page_lines_with_bbox and not paper_title:
                t_cands = [ln for ln, _ in page_lines_with_bbox[:6] if len(ln) >= 10 and not re.match(r"^(arxiv|doi|vol\.|issn|\d{4})", ln, re.I)]
                paper_title = t_cands[0] if t_cands else page_lines_with_bbox[0][0]
                if len(t_cands) >= 2 and len(t_cands[1]) < 120:
                    paper_authors = t_cands[1]

            # First scan table/figure captions & extract structured PDF tables on THIS page
            # so table cell fragments inside detected table bboxes are NOT duplicated as prose paragraphs!
            for ln, bb in page_lines_with_bbox:
                m_fig_pre = FIG_CAPTION_RE.match(ln)
                if m_fig_pre and not PROSE_VERB_START_RE.match(m_fig_pre.group(2).strip()):
                    fc_entry = {
                        "kind": "figure",
                        "id": f"Figure {m_fig_pre.group(1)}",
                        "num": str(m_fig_pre.group(1)),
                        "caption": m_fig_pre.group(2).strip(),
                        "source_file": pdf_p.name,
                        "page": p_num,
                        "bbox": bb,
                        "locator": f"{pdf_p.name} p.{p_num} (Figure {m_fig_pre.group(1)})",
                    }
                    captions.append(fc_entry)
                    page_fig_caps.append(fc_entry)
                    continue
                m_tbl_pre = TBL_CAPTION_RE.match(ln)
                if m_tbl_pre and not PROSE_VERB_START_RE.match(m_tbl_pre.group(2).strip()):
                    tc_entry = {
                        "kind": "table",
                        "id": f"Table {m_tbl_pre.group(1)}",
                        "num": str(m_tbl_pre.group(1)),
                        "caption": m_tbl_pre.group(2).strip(),
                        "source_file": pdf_p.name,
                        "page": p_num,
                        "bbox": bb,
                        "locator": f"{pdf_p.name} p.{p_num} (Table {m_tbl_pre.group(1)})",
                    }
                    captions.append(tc_entry)
                    page_tbl_caps.append(tc_entry)

            page_tables = _extract_pdf_page_tables(page, pdf_p, p_num, page_tbl_caps)
            extracted_tables.extend(page_tables)
            tbl_bboxes = [pt["bbox_pt"] for pt in page_tables if pt.get("bbox_pt")]

            p_blk_ord = 0
            for ln, bb in page_lines_with_bbox:
                full_page_text_parts.append(ln)
                m_fig = FIG_CAPTION_RE.match(ln)
                if m_fig and not PROSE_VERB_START_RE.match(m_fig.group(2).strip()):
                    continue
                m_tbl = TBL_CAPTION_RE.match(ln)
                if m_tbl and not PROSE_VERB_START_RE.match(m_tbl.group(2).strip()):
                    continue
                cx_b = (bb[0] + bb[2]) * 0.5
                cy_b = (bb[1] + bb[3]) * 0.5
                if any((tb[0] - 4.0) <= cx_b <= (tb[2] + 4.0) and (tb[1] - 4.0) <= cy_b <= (tb[3] + 4.0) for tb in tbl_bboxes):
                    continue
                m_hd = HEADING_RE.match(ln)
                if m_hd and len(ln) <= 95:
                    if cur_sec["paragraphs"]:
                        sections.append(cur_sec)
                    role = _map_section_keyword_to_role(m_hd.group(1).lower())
                    cur_sec = {
                        "heading": ln,
                        "role": role,
                        "source_file": pdf_p.name,
                        "page": p_num,
                        "locator": f"{pdf_p.name} p.{p_num} §{m_hd.group(1)}",
                        "paragraphs": [],
                    }
                    continue
                if len(ln) >= 16:
                    p_blk_ord += 1
                    pid = f"P_{pdf_p.stem}_p{p_num}_b{p_blk_ord}"
                    q_toks = extract_quantitative_tokens(ln)
                    p_obj = {
                        "evidence_id": pid,
                        "text": ln,
                        "source_file": pdf_p.name,
                        "page": p_num,
                        "bbox_pt": bb,
                        "section_role": cur_sec["role"],
                        "section_heading": cur_sec["heading"],
                        "locator": f"{pdf_p.name} p.{p_num} §{cur_sec['heading'][:32]}",
                        "quant_tokens": q_toks,
                    }
                    cur_sec["paragraphs"].append(p_obj)
                    source_index_paragraphs.append(p_obj)

            joined_page = "\n".join(full_page_text_parts)
            pages_records.append({
                "source_file": pdf_p.name,
                "page": p_num,
                "char_count": len(joined_page),
                "preview": " ".join(full_page_text_parts[:4])[:360],
                "quant_tokens": extract_quantitative_tokens(joined_page),
            })

            # Spatially caption-fenced figure extraction on THIS page (never across pages!)
            if page_fig_caps:
                extracted_figures.extend(
                    _extract_caption_fenced_pdf_figures(page, pdf_p, p_num, page_fig_caps, norm_dir)
                )

        if cur_sec["paragraphs"]:
            sections.append(cur_sec)
        doc.close()

    # Parse Markdown / LaTeX / plain text files with exact 1-based line numbers + pipe tables
    for tp in text_paths:
        if not tp.is_file():
            continue
        raw = tp.read_text(encoding="utf-8", errors="replace")
        raw_lines = raw.splitlines()
        non_empty = [ln.strip() for ln in raw_lines if ln.strip()]
        if non_empty and not paper_title:
            paper_title = re.sub(r"^#+\s*", "", non_empty[0])[:160]
        cur_sec = {"heading": tp.stem, "role": "overview", "source_file": tp.name, "page": 1, "locator": f"{tp.name}:L1", "paragraphs": []}
        for lno, orig_ln in enumerate(raw_lines, start=1):
            ln = orig_ln.strip()
            if not ln or (ln.startswith("|") and ln.endswith("|")):
                continue
            m_fig = FIG_CAPTION_RE.match(re.sub(r"^[>*\-\s]+", "", ln))
            if m_fig and not PROSE_VERB_START_RE.match(m_fig.group(2).strip()):
                captions.append({
                    "kind": "figure",
                    "id": f"Figure {m_fig.group(1)}",
                    "num": str(m_fig.group(1)),
                    "caption": m_fig.group(2).strip(),
                    "source_file": tp.name,
                    "page": 1,
                    "line": lno,
                    "locator": f"{tp.name}:L{lno} (Figure {m_fig.group(1)})",
                })
                continue
            m_tbl = TBL_CAPTION_RE.match(re.sub(r"^[>*\-\s]+", "", ln))
            if m_tbl and not PROSE_VERB_START_RE.match(m_tbl.group(2).strip()):
                captions.append({
                    "kind": "table",
                    "id": f"Table {m_tbl.group(1)}",
                    "num": str(m_tbl.group(1)),
                    "caption": m_tbl.group(2).strip(),
                    "source_file": tp.name,
                    "page": 1,
                    "line": lno,
                    "locator": f"{tp.name}:L{lno} (Table {m_tbl.group(1)})",
                })
                continue
            m_hd = HEADING_RE.match(ln)
            if m_hd or ln.startswith("#"):
                if cur_sec["paragraphs"]:
                    sections.append(cur_sec)
                clean_h = re.sub(r"^#+\s*", "", ln)
                role = _map_section_keyword_to_role(m_hd.group(1).lower() if m_hd else clean_h.lower())
                cur_sec = {
                    "heading": clean_h,
                    "role": role,
                    "source_file": tp.name,
                    "page": 1,
                    "locator": f"{tp.name}:L{lno} §{clean_h[:32]}",
                    "paragraphs": [],
                }
                continue
            if len(ln) >= 12:
                clean_p = re.sub(r"^[\-\*•]\s*", "", ln)
                pid = f"P_{tp.stem}_L{lno}"
                p_obj = {
                    "evidence_id": pid,
                    "text": clean_p,
                    "source_file": tp.name,
                    "page": 1,
                    "line": lno,
                    "section_role": cur_sec["role"],
                    "section_heading": cur_sec["heading"],
                    "locator": f"{tp.name}:L{lno} §{cur_sec['heading'][:32]}",
                    "quant_tokens": extract_quantitative_tokens(clean_p),
                }
                cur_sec["paragraphs"].append(p_obj)
                source_index_paragraphs.append(p_obj)
        if cur_sec["paragraphs"]:
            sections.append(cur_sec)
        extracted_tables.extend(_parse_markdown_tables(raw, tp.name, captions))

    # Bind standalone figure assets by exact figure_num_exact (NEVER positional cross-document guessing!)
    fig_caps = [c for c in captions if c["kind"] == "figure"]
    covered_fig_nums = {str(f.get("figure_num_exact", "")).lower() for f in extracted_figures if f.get("figure_num_exact")}
    final_figures: list[dict[str, Any]] = []

    # Prefer standalone high-res figure files when provided, enriched with exact matching caption
    for sf in standalone_figs_raw:
        fnum = str(sf.get("figure_num_exact") or "").strip().lower()
        if fnum:
            matched_c = next((c for c in fig_caps if str(c["num"]).strip().lower() == fnum), None)
            if matched_c:
                sf["caption_hint"] = matched_c["caption"]
                sf["source_figure_id"] = matched_c["id"]
                sf["locator"] = f"{sf['locator']} | {matched_c['locator']}"
        final_figures.append(sf)

    standalone_nums = {str(f.get("figure_num_exact") or "").lower() for f in standalone_figs_raw if f.get("figure_num_exact")}
    for pf in extracted_figures:
        pnum_l = str(pf.get("figure_num_exact") or "").lower()
        if pnum_l and pnum_l in standalone_nums:
            continue
        final_figures.append(pf)

    return {
        "paper_title": paper_title,
        "paper_authors": paper_authors,
        "pages": pages_records,
        "sections": sections,
        "captions": captions,
        "figures": final_figures,
        "tables": extracted_tables,
        "source_index": {
            "paragraphs": source_index_paragraphs,
            "figures": final_figures,
            "tables": extracted_tables,
        },
        "extraction_errors": extraction_errors,
    }


def _map_section_keyword_to_role(kw: str) -> str:
    if any(k in kw for k in ("abstract", "摘要")):
        return "abstract"
    if any(k in kw for k in ("intro", "引言", "背景", "background", "problem", "related")):
        return "problem"
    if any(k in kw for k in ("method", "framework", "方法", "模型")):
        return "method"
    if any(k in kw for k in ("experiment", "result", "结果", "ablation", "setup")):
        return "results"
    if any(k in kw for k in ("limit", "局限", "限制", "discuss")):
        return "limitations"
    if any(k in kw for k in ("conclu", "结论", "总结")):
        return "conclusion"
    return "overview"
