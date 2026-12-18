#!/usr/bin/env python3
"""Role-Aware Discovery, Per-Token Style Extractor, Portable Symbol Compiler, Source Evidence Freezer & Plan Validator (v3).

Upgrades over v2:
1. Per-token style precedence (`build_style_config`) with `token_sources` provenance across all documented
   typography, geometry, connector, layout, and partial `semantic_roles` knobs without clobbering siblings.
2. Standards-aware `<symbol>` compilation (`compile_svg_file_to_symbol`, `extract_reference_symbols`) using
   full CSS cascade (`!important`, rule order, combinators), transitive `<symbol>`/gradient/clip dependency
   closure, quoted/spaced `url( '#id' )` collision-free ID namespacing, and canonical `definition_sha256`.
3. Cross-directory continuation manifest recovery (`case-0103`/`0104`): resolves `reuse_protocol.style_config_ref`
   and stage/asset relative paths against the declaring mapping file's directory, deduplicates paired `.svg`/`.png`
   exports, and preserves series-default, stage-local, and node-local `object_type -> asset_id` binding scopes.
4. Separation of `operation` (`keep`, `add`, `replace`) from `action` (`unify_existing`, `unify_raster`,
   `synthesize_new`, `replace_figure`, `hybrid_image_edit`, `pure_png`), 3-pass deterministic replacement target
   resolution (`exact ID -> mapped path -> unique stem`), independent `output_svg`/`output_png` merging, and
   separate `old_source` vs `replacement_source` tracking.
5. Pre-mutation immutable source evidence freezing (`frozen_source_evidence.json`) capturing stable node/edge IDs,
   directed connectivity, exact label run multisets, protected plot/data layers, and unknown counts as `None`.
6. Lean editable `series_plan.json` (keeping full base64/symbol payloads in `asset_catalog_full.json`) plus
   `validate_and_patch_plan()` keyed by stable IDs or JSON pointers with actionable JSON-pointer diagnostics.
"""
from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import json
import math
import re
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any

from contract_guard import (
     _fallback_parse_nested_yaml,
    atomic_write_json,
    load_resources_manifest,
    set_json_pointer,
)
from svg_geometry_and_css import (
    IDENTITY_AFFINE,
    INHERITABLE_SVG_PROPS,
    NON_RENDERED_CONTAINERS,
    PRESENTATION_SVG_PROPS,
    SHAPE_TAGS,
    SVG_NS,
    XLINK_NS,
    compute_cascaded_styles,
    compute_world_geometry,
    connector_endpoints_and_tangents_world,
    darken_hex,
    extract_id_references_from_text,
    hex_to_rgb,
    infer_layout_orientation_from_nodes,
    is_element_effectively_hidden,
    lighten_hex,
    local_tag,
    namespace_svg_fragment_ids,
    normalize_hex_color,
    parse_inline_style,
    parse_number_list,
    parse_numeric_px,
    parse_svg_stylesheet_rules,
    parse_viewbox,
    rgb_to_hex,
    sample_path_points,
    slugify_id,
)

ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)

DEFAULT_SCIENTIFIC_PALETTE = {
    "primary": "#1F4E79",
    "secondary": "#2E75B6",
    "accent": "#D97706",
    "success": "#0D9488",
    "highlight": "#7C3AED",
    "danger": "#DC2626",
    "neutral_stroke": "#334155",
    "neutral_fill": "#F1F5F9",
    "canvas_bg": "#FFFFFF",
    "text_primary": "#0F172A",
    "text_secondary": "#475569",
}

ROLE_COLOR_CYCLE = ["#1F4E79", "#0D9488", "#2E75B6", "#D97706", "#7C3AED", "#BE123C", "#047857", "#4338CA"]

_EXPLICIT_CONNECTOR_TOKEN_RE = re.compile(r"(?:^|[-_\s])(arrow|connector|conn|flow|link|pathway)(?:$|[-_\s])", re.IGNORECASE)
_PLOT_TRACE_HINT_RE = re.compile(r"(trace|spectrum|raman|xrd|curve|plot|axis|axes|tick|gridline|scalebar|scale_bar|baseline)", re.IGNORECASE)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def is_near_white_or_black(hex_color: str) -> tuple[bool, bool]:
    r, g, b = hex_to_rgb(hex_color)
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    sat = max(r, g, b) - min(r, g, b)
    return (lum > 240 and sat < 18), (lum < 32 and sat < 24)


def is_viable_anchor_color(hex_color: str) -> bool:
    r, g, b = hex_to_rgb(hex_color)
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    sat = max(r, g, b) - min(r, g, b)
    return 24.0 <= lum <= 208.0 and sat >= 20


# Backward-compatible helpers kept for external callers
def parse_svg_css_rules(root: ET.Element) -> list[dict[str, Any]]:
    return parse_svg_stylesheet_rules(root)


def effective_style_map(
    elem: ET.Element,
    css_rules: Any = None,
    inherited: dict[str, str] | None = None,
) -> dict[str, str]:
    eff: dict[str, str] = {}
    if inherited:
        for ip in INHERITABLE_SVG_PROPS:
            if ip in inherited:
                eff[ip] = inherited[ip]
    for attr in PRESENTATION_SVG_PROPS:
        if elem.get(attr) is not None:
            eff[attr] = str(elem.get(attr)).strip()
    if isinstance(css_rules, dict):
        tag = local_tag(elem)
        if tag in css_rules:
            eff.update(css_rules[tag])
        for cls in (elem.get("class") or "").split():
            if f".{cls}" in css_rules:
                eff.update(css_rules[f".{cls}"])
        eid = elem.get("id")
        if eid and f"#{eid}" in css_rules:
            eff.update(css_rules[f"#{eid}"])
    eff.update(parse_inline_style(elem.get("style")))
    return eff


# ---------------------------------------------------------------------------
# Reference Style Mining (SVG & Raster)
# ---------------------------------------------------------------------------


def extract_style_from_svg(svg_path: Path) -> dict[str, Any]:
    """Mine chromatic palette, typography, stroke widths, and corner radii from visible elements of a reference SVG."""
    try:
        tree = ET.parse(svg_path)
        root = tree.getroot()
    except Exception:
        return {}

    cascaded, parent_map = compute_cascaded_styles(root)
    chromatic_counts: Counter[str] = Counter()
    font_families: Counter[str] = Counter()
    font_sizes: list[float] = []
    stroke_widths: list[float] = []
    radii: list[float] = []
    bg_color = "#FFFFFF"

    _, _, canvas_w, canvas_h = parse_viewbox(
        root.get("viewBox"),
        parse_numeric_px(root.get("width"), 800.0),
        parse_numeric_px(root.get("height"), 400.0),
    )

    for elem in root.iter():
        if elem is root or is_element_effectively_hidden(elem, cascaded, parent_map):
            continue
        tag = local_tag(elem)
        eff = cascaded.get(elem, {})
        fill_hex = normalize_hex_color(eff.get("fill"))
        stroke_hex = normalize_hex_color(eff.get("stroke"))

        if tag == "rect":
            rw = parse_numeric_px(elem.get("width"), 0.0, container_px=canvas_w)
            rh = parse_numeric_px(elem.get("height"), 0.0, container_px=canvas_h)
            if rw >= canvas_w * 0.9 and rh >= canvas_h * 0.9 and fill_hex:
                bg_color = fill_hex
                continue
            if eff.get("rx"):
                rx_val = parse_numeric_px(eff.get("rx"), 0.0, container_px=canvas_w)
                if 0 < rx_val <= 40:
                    radii.append(rx_val)
            if fill_hex and is_viable_anchor_color(fill_hex):
                chromatic_counts[fill_hex] += 2
        elif fill_hex and tag not in {"text", "tspan", "g", "svg"}:
            if is_viable_anchor_color(fill_hex):
                chromatic_counts[fill_hex] += 2

        if stroke_hex and tag not in {"g", "svg", "text", "tspan"}:
            if is_viable_anchor_color(stroke_hex):
                chromatic_counts[stroke_hex] += 3

        if eff.get("stroke-width") and tag not in {"g", "svg", "text", "tspan"}:
            sw = parse_numeric_px(eff.get("stroke-width"), 0.0)
            if 0.4 <= sw <= 10.0:
                stroke_widths.append(round(sw, 2))

        if tag in {"text", "tspan"}:
            ff = eff.get("font-family")
            if ff:
                clean_ff = ff.strip().strip("\"'")
                if clean_ff:
                    font_families[clean_ff] += 1
            if eff.get("font-size"):
                fs = parse_numeric_px(eff.get("font-size"), 0.0)
                if 7.0 <= fs <= 48.0:
                    font_sizes.append(round(fs, 1))

    top_colors = [c for c, _ in chromatic_counts.most_common(6)]
    out: dict[str, Any] = {"canvas_bg": bg_color, "source_file": str(svg_path)}
    if top_colors:
        out["extracted_palette"] = top_colors
    if font_families:
        primary_font = font_families.most_common(1)[0][0]
        if "sans-serif" not in primary_font.lower() and "serif" not in primary_font.lower():
            primary_font = f"{primary_font}, Arial, Helvetica, sans-serif"
        out["font_family"] = primary_font
    if font_sizes:
        font_sizes_sorted = sorted(font_sizes)
        out["node_label_size"] = font_sizes_sorted[(len(font_sizes_sorted) - 1) // 2]
        out["title_size"] = max(font_sizes_sorted[-1], out["node_label_size"] + 3.0)
    if stroke_widths:
        out["stroke_width"] = Counter(stroke_widths).most_common(1)[0][0]
    if radii:
        out["corner_radius"] = Counter([round(r, 1) for r in radii]).most_common(1)[0][0]
    return out


def extract_style_from_raster(img_path: Path) -> dict[str, Any]:
    try:
        from PIL import Image
    except Exception:
        return {}
    try:
        with Image.open(img_path) as im:
            rgba = im.convert("RGBA")
            small = rgba.resize((min(160, rgba.width), min(160, rgba.height)))
            raw_b = small.tobytes()
            pixels = [(raw_b[i], raw_b[i + 1], raw_b[i + 2], raw_b[i + 3]) for i in range(0, len(raw_b), 4)]
    except Exception:
        return {}
    if not pixels:
        return {}

    w, h = small.size
    border_px = [
        pixels[y * w + x][:3]
        for y in range(h)
        for x in range(w)
        if (x in (0, w - 1) or y in (0, h - 1)) and pixels[y * w + x][3] >= 40
    ]
    if border_px:
        q_border = Counter(((r // 8) * 8, (g // 8) * 8, (b // 8) * 8) for r, g, b in border_px)
        br, bg, bb = q_border.most_common(1)[0][0]
        bg_hex = rgb_to_hex(br, bg, bb)
    else:
        bg_hex = "#FFFFFF"

    buckets: Counter[tuple[int, int, int]] = Counter()
    for r, g, b, a in pixels:
        if a < 40:
            continue
        sat = max(r, g, b) - min(r, g, b)
        lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
        if sat < 24 or lum > 208 or lum < 25:
            continue
        buckets[((r // 16) * 16 + 8, (g // 16) * 16 + 8, (b // 16) * 16 + 8)] += 1

    distinct: list[str] = []
    for (r, g, b), _ in buckets.most_common(24):
        cand = rgb_to_hex(r, g, b)
        if all(sum((a - c) ** 2 for a, c in zip(hex_to_rgb(cand), hex_to_rgb(prev))) >= 2200 for prev in distinct):
            distinct.append(cand)
        if len(distinct) >= 6:
            break

    out: dict[str, Any] = {"canvas_bg": bg_hex, "source_file": str(img_path)}
    if distinct:
        out["extracted_palette"] = distinct
    return out


# ---------------------------------------------------------------------------
# Portable Asset `<symbol>` Compilation (Standards-Aware CSS & Collision-Free IDs)
# ---------------------------------------------------------------------------


def _canonical_symbol_hash(sym_xml: str) -> str:
    """Compute DOM-canonicalized `<symbol>` hash invariant to `xmlns` serializer prefixes & whitespace."""
    try:
        el = ET.fromstring(sym_xml)

        def _canon_node(n: ET.Element) -> Any:
            attrs = sorted(
                (k.split("}", 1)[-1] if "}" in k else k, re.sub(r"\s+", " ", str(v).strip()))
                for k, v in n.attrib.items()
                if not k.startswith("xmlns")
            )
            txt = (n.text or "").strip()
            children = [_canon_node(c) for c in list(n)]
            return [local_tag(n), attrs, txt, children]

        return sha256_text(json.dumps(_canon_node(el), ensure_ascii=False, separators=(",", ":")))[:16]
    except Exception:
        norm = re.sub(r"\s+", " ", sym_xml.strip())
        return sha256_text(norm)[:16]


def build_builtin_symbols(primary_hex: str, secondary_hex: str, accent_hex: str) -> dict[str, dict[str, Any]]:
    light_p = lighten_hex(primary_hex, 0.80)
    light_s = lighten_hex(secondary_hex, 0.82)
    light_a = lighten_hex(accent_hex, 0.82)
    defs = {
        "catalyst": (
            "0 0 48 48",
            "Catalyst / Nanoparticle active site",
            f'<circle cx="24" cy="24" r="17" fill="{light_p}" stroke="{primary_hex}" stroke-width="2.2"/>'
            f'<circle cx="24" cy="24" r="10" fill="{secondary_hex}" opacity="0.25"/>'
            f'<circle cx="17" cy="18" r="3" fill="{accent_hex}"/>'
            f'<circle cx="30" cy="19" r="2.6" fill="{accent_hex}"/>'
            f'<circle cx="24" cy="30" r="2.8" fill="{accent_hex}"/>',
        ),
        "substrate": (
            "0 0 48 48",
            "Reactant / Substrate molecule",
            f'<polygon points="24,6 40,15 40,33 24,42 8,33 8,15" fill="{light_s}" stroke="{secondary_hex}" stroke-width="2.2" stroke-linejoin="round"/>'
            f'<circle cx="24" cy="24" r="6" fill="none" stroke="{secondary_hex}" stroke-width="1.8"/>',
        ),
        "intermediate": (
            "0 0 48 48",
            "Reaction intermediate / Transition state",
            f'<rect x="9" y="9" width="30" height="30" rx="8" fill="{light_a}" stroke="{accent_hex}" stroke-width="2.2" stroke-dasharray="4,2"/>'
            f'<path d="M 16 24 L 24 16 L 32 24 L 24 32 Z" fill="{accent_hex}" opacity="0.75"/>',
        ),
        "product": (
            "0 0 48 48",
            "Target product / Synthesized output",
            f'<polygon points="24,5 30,17 43,19 33,28 36,41 24,35 12,41 15,28 5,19 18,17" fill="{light_p}" stroke="{primary_hex}" stroke-width="2.0" stroke-linejoin="round"/>',
        ),
        "cell": (
            "0 0 48 48",
            "Biological cell / Organelle",
            f'<ellipse cx="24" cy="24" rx="19" ry="15" fill="{light_s}" stroke="{secondary_hex}" stroke-width="2.2"/>'
            f'<ellipse cx="22" cy="24" rx="7" ry="5.5" fill="{secondary_hex}" opacity="0.45" stroke="{primary_hex}" stroke-width="1.5"/>',
        ),
        "receptor": (
            "0 0 48 48",
            "Receptor / Binding protein",
            f'<path d="M 14 10 C 14 20, 24 22, 24 26 L 24 40 M 34 10 C 34 20, 24 22, 24 26" fill="none" stroke="{primary_hex}" stroke-width="3.0" stroke-linecap="round"/>'
            f'<circle cx="24" cy="12" r="4.5" fill="{accent_hex}"/>',
        ),
        "electrode": (
            "0 0 48 48",
            "Electrode / Layered active material",
            f'<rect x="10" y="7" width="10" height="34" rx="2" fill="{primary_hex}"/>'
            f'<rect x="24" y="10" width="14" height="28" rx="3" fill="{light_s}" stroke="{secondary_hex}" stroke-width="2"/>'
            f'<line x1="15" y1="3" x2="15" y2="7" stroke="{primary_hex}" stroke-width="2.5"/>',
        ),
        "ion": (
            "0 0 48 48",
            "Charge carrier / Ion species",
            f'<circle cx="24" cy="24" r="14" fill="{light_a}" stroke="{accent_hex}" stroke-width="2.2"/>'
            f'<line x1="18" y1="24" x2="30" y2="24" stroke="{accent_hex}" stroke-width="2.4" stroke-linecap="round"/>'
            f'<line x1="24" y1="18" x2="24" y2="30" stroke="{accent_hex}" stroke-width="2.4" stroke-linecap="round"/>',
        ),
        "reactor": (
            "0 0 48 48",
            "Reactor / Experimental vessel",
            f'<path d="M 18 8 L 30 8 M 21 8 L 21 17 L 10 36 C 9 38, 10 41, 13 41 L 35 41 C 38 41, 39 38, 38 36 L 27 17 L 27 8" fill="{light_p}" stroke="{primary_hex}" stroke-width="2.2" stroke-linejoin="round"/>'
            f'<path d="M 14 33 L 34 33" stroke="{secondary_hex}" stroke-width="2.0" stroke-dasharray="3,2"/>',
        ),
        "sensor": (
            "0 0 48 48",
            "Detector / Characterization module",
            f'<rect x="8" y="12" width="32" height="24" rx="5" fill="{light_p}" stroke="{primary_hex}" stroke-width="2.2"/>'
            f'<polyline points="13,26 19,26 22,18 26,31 29,23 35,23" fill="none" stroke="{accent_hex}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>',
        ),
        "module": (
            "0 0 48 48",
            "Process / Computation / Mechanism module",
            f'<rect x="8" y="10" width="32" height="28" rx="6" fill="{light_p}" stroke="{primary_hex}" stroke-width="2.2"/>'
            f'<line x1="14" y1="19" x2="34" y2="19" stroke="{secondary_hex}" stroke-width="2" stroke-linecap="round"/>'
            f'<line x1="14" y1="27" x2="28" y2="27" stroke="{secondary_hex}" stroke-width="2" stroke-linecap="round"/>',
        ),
    }
    catalog: dict[str, dict[str, Any]] = {}
    for key, (vb, meaning, inner_xml) in defs.items():
        sym_id = f"asset-{key}"
        xml_str = f'<symbol id="{sym_id}" viewBox="{vb}">{inner_xml}</symbol>'
        catalog[key] = {
            "asset_id": key,
            "symbol_id": sym_id,
            "source_kind": "builtin_vector",
            "source_path": f"builtin://{key}",
            "viewBox": vb,
            "preserveAspectRatio": "xMidYMid meet",
            "scientific_meaning": meaning,
            "aliases": [key],
            "color_mode": "role_adaptive",
            "definition_sha256": _canonical_symbol_hash(xml_str),
            "svg_symbol_xml": xml_str,
        }
    return catalog


def _apply_cascaded_props_to_symbol_tree(src_node: ET.Element, dst_node: ET.Element, cascaded: dict[ET.Element, dict[str, str]]) -> None:
    """Copy cascaded CSS properties onto cloned asset primitives (overwriting stale presentation attributes overridden by CSS!)."""
    eff = cascaded.get(src_node, {})
    for prop in PRESENTATION_SVG_PROPS:
        if prop in eff and prop != "font-size":
            # Write directly onto presentation attribute and remove conflicting inline style so symbol is self-contained
            dst_node.set(prop, eff[prop])
        elif prop == "font-size" and src_node.get("font-size") is not None and "font-size" in eff:
            dst_node.set("font-size", eff["font-size"])
    if "style" in dst_node.attrib:
        del dst_node.attrib["style"]
    if "class" in dst_node.attrib:
        del dst_node.attrib["class"]
    for s_ch, d_ch in zip(list(src_node), list(dst_node)):
        _apply_cascaded_props_to_symbol_tree(s_ch, d_ch, cascaded)


def compile_svg_file_to_symbol(svg_path: Path, asset_id: str, meaning: str = "") -> dict[str, Any] | None:
    try:
        tree = ET.parse(svg_path)
        root = tree.getroot()
    except Exception:
        return None

    vb = root.get("viewBox")
    if not vb:
        w = parse_numeric_px(root.get("width"), 64.0)
        h = parse_numeric_px(root.get("height"), 64.0)
        vb = f"0 0 {w:g} {h:g}"
    par = root.get("preserveAspectRatio") or "xMidYMid meet"

    cascaded, _ = compute_cascaded_styles(root)
    root_eff = cascaded.get(root, {})
    sym_id = f"asset-{slugify_id(asset_id)}"
    sym_elem = ET.Element(f"{{{SVG_NS}}}symbol", {"id": sym_id, "viewBox": vb, "preserveAspectRatio": par})
    for rprop in ("fill", "stroke", "stroke-width", "stroke-linecap", "stroke-linejoin", "opacity", "fill-rule"):
        if rprop in root_eff:
            sym_elem.set(rprop, root_eff[rprop])

    for child in list(root):
        ctag = local_tag(child)
        if ctag in {"style", "title", "desc", "metadata"}:
            continue
        cloned = copy.deepcopy(child)
        _apply_cascaded_props_to_symbol_tree(child, cloned, cascaded)
        sym_elem.append(cloned)

    namespace_svg_fragment_ids(sym_elem, sym_id, skip_root=True)
    xml_str = ET.tostring(sym_elem, encoding="unicode")
    return {
        "asset_id": asset_id,
        "symbol_id": sym_id,
        "source_kind": "external_svg",
        "source_path": str(svg_path),
        "viewBox": vb,
        "preserveAspectRatio": par,
        "scientific_meaning": meaning or f"Asset loaded from {svg_path.name}",
        "aliases": sorted({asset_id, svg_path.stem, slugify_id(svg_path.stem)}),
        "color_mode": "preserve_intrinsic",
        "definition_sha256": _canonical_symbol_hash(xml_str),
        "svg_symbol_xml": xml_str,
    }


def compile_raster_file_to_symbol(img_path: Path, asset_id: str, meaning: str = "") -> dict[str, Any] | None:
    try:
        raw = img_path.read_bytes()
    except Exception:
        return None
    w, h = 64, 64
    mime = "image/png" if img_path.suffix.lower() == ".png" else ("image/webp" if img_path.suffix.lower() == ".webp" else "image/jpeg")
    try:
        from PIL import Image

        with Image.open(img_path) as im:
            w, h = im.size
    except Exception:
        pass
    b64 = base64.b64encode(raw).decode("ascii")
    sym_id = f"asset-{slugify_id(asset_id)}"
    vb = f"0 0 {w} {h}"
    uri = f"data:{mime};base64,{b64}"
    sym_el = ET.Element(f"{{{SVG_NS}}}symbol", {"id": sym_id, "viewBox": vb, "preserveAspectRatio": "xMidYMid meet"})
    ET.SubElement(
        sym_el,
        f"{{{SVG_NS}}}image",
        {
            "x": "0",
            "y": "0",
            "width": str(w),
            "height": str(h),
            "href": uri,
            f"{{{XLINK_NS}}}href": uri,
            "preserveAspectRatio": "xMidYMid meet",
        },
    )
    xml_str = ET.tostring(sym_el, encoding="unicode")
    return {
        "asset_id": asset_id,
        "symbol_id": sym_id,
        "source_kind": "external_raster",
        "source_path": str(img_path),
        "viewBox": vb,
        "preserveAspectRatio": "xMidYMid meet",
        "scientific_meaning": meaning or f"Raster asset loaded from {img_path.name}",
        "aliases": sorted({asset_id, img_path.stem, slugify_id(img_path.stem)}),
        "color_mode": "preserve_intrinsic",
        "definition_sha256": sha256_bytes(raw)[:16],
        "svg_symbol_xml": xml_str,
    }


def extract_reference_symbols(svg_path: Path) -> dict[str, dict[str, Any]]:
    """Extract reusable `<symbol>` definitions from a reference SVG with full transitive dependency closure
    (including dependent `<symbol>`, `<linearGradient>`, `<clipPath>`, `<mask>`, `<filter>`, `<pattern>`).
    """
    found: dict[str, dict[str, Any]] = {}
    try:
        tree = ET.parse(svg_path)
        root = tree.getroot()
    except Exception:
        return found
    cascaded, _ = compute_cascaded_styles(root)
    defs_by_id: dict[str, ET.Element] = {}
    for elem in root.iter():
        if elem.get("id") and elem is not root:
            defs_by_id[str(elem.get("id"))] = elem

    for elem in root.iter():
        if local_tag(elem) == "symbol" and elem.get("id"):
            raw_id = str(elem.get("id"))
            clean_key = re.sub(r"^asset[-_]", "", raw_id)
            sym_id = f"asset-{slugify_id(clean_key)}"
            vb = elem.get("viewBox") or "0 0 48 48"
            par = elem.get("preserveAspectRatio") or "xMidYMid meet"
            cloned = copy.deepcopy(elem)
            _apply_cascaded_props_to_symbol_tree(elem, cloned, cascaded)
            cloned.set("id", sym_id)
            cloned.set("viewBox", vb)
            cloned.set("preserveAspectRatio", par)

            # Full multi-hop transitive closure including dependent symbols, gradients, clips, filters!
            collected_deps: list[str] = []
            visited_deps: set[str] = {raw_id}
            queue = sorted(extract_id_references_from_text(ET.tostring(cloned, encoding="unicode")))
            while queue:
                did = queue.pop(0)
                if did in visited_deps or did not in defs_by_id:
                    continue
                visited_deps.add(did)
                collected_deps.append(did)
                dep_xml = ET.tostring(defs_by_id[did], encoding="unicode")
                for nd_id in sorted(extract_id_references_from_text(dep_xml)):
                    if nd_id not in visited_deps:
                        queue.append(nd_id)

            if collected_deps:
                inner_defs = ET.Element(f"{{{SVG_NS}}}defs")
                for did in collected_deps:
                    src_dep = defs_by_id[did]
                    dep_clone = copy.deepcopy(src_dep)
                    _apply_cascaded_props_to_symbol_tree(src_dep, dep_clone, cascaded)
                    inner_defs.append(dep_clone)
                cloned.insert(0, inner_defs)

            namespace_svg_fragment_ids(cloned, sym_id, skip_root=True)
            xml_str = ET.tostring(cloned, encoding="unicode")
            found[clean_key] = {
                "asset_id": clean_key,
                "symbol_id": sym_id,
                "source_kind": "reference_symbol",
                "source_path": f"{svg_path}#symbol:{raw_id}",
                "viewBox": vb,
                "preserveAspectRatio": par,
                "scientific_meaning": f"Symbol '{raw_id}' from reference SVG {svg_path.name}",
                "aliases": sorted({clean_key, raw_id, slugify_id(clean_key)}),
                "color_mode": "preserve_intrinsic",
                "definition_sha256": _canonical_symbol_hash(xml_str),
                "svg_symbol_xml": xml_str,
            }
    return found


def _resolve_input_path(raw_path: str | Path | None, base_dirs: list[Path], res_map: dict[str, str]) -> Path | None:
    if raw_path is None:
        return None
    s = str(raw_path).strip()
    if not s or "#symbol:" in s or s.startswith("builtin://"):
        return None
    if s in res_map and Path(res_map[s]).exists():
        return Path(res_map[s])
    p = Path(s)
    if p.is_absolute() and p.exists():
        return p
    for b in base_dirs:
        cand = b / p
        if cand.exists():
            return cand
    return None


def _load_structured_config_file(path: Path) -> dict[str, Any]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix.lower() == ".json" or raw.lstrip().startswith("{"):
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else {}
    try:
        import yaml  # type: ignore

        obj = yaml.safe_load(raw)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        obj = _fallback_parse_nested_yaml(raw)
        return obj if isinstance(obj, dict) else {}


# ---------------------------------------------------------------------------
# Per-Token Precedence Style Config Builder (Preserving Partial Role Siblings)
# ---------------------------------------------------------------------------


def build_style_config(
    case_data: dict[str, Any],
    task_md: str,
    base_dirs: list[Path],
    res_manifest: dict[str, Any],
    discovered_ref_files: list[Path],
    existing_style_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build unified `style_config.json` with per-token provenance (`token_sources`) and non-destructive partial role merging."""
    palette = copy.deepcopy(DEFAULT_SCIENTIFIC_PALETTE)
    provenance: dict[str, str] = {"base": "scientific_default"}
    token_sources: dict[str, str] = {f"palette.{k}": "default" for k in palette}

    typography: dict[str, Any] = {
        "font_family": "Arial, Helvetica, 'Noto Sans SC', 'PingFang SC', sans-serif",
        "title_size": 16.0,
        "stage_header_size": 14.0,
        "node_label_size": 12.5,
        "sublabel_size": 11.0,
        "edge_label_size": 11.0,
        "annotation_size": 11.0,
        "title_weight": "700",
        "label_weight": "600",
        "body_weight": "400",
        "text_color": "#0F172A",
    }
    for k in typography:
        token_sources[f"typography.{k}"] = "default"

    geometry: dict[str, Any] = {
        "node_stroke_width": 2.0,
        "connector_stroke_width": 2.0,
        "container_stroke_width": 1.5,
        "corner_radius": 8.0,
        "icon_box_size": 36.0,
        "node_min_width": 136.0,
        "node_min_height": 68.0,
        "node_gap_x": 64.0,
        "node_gap_y": 52.0,
        "canvas_padding": 36.0,
    }
    for k in geometry:
        token_sources[f"geometry.{k}"] = "default"

    connectors: dict[str, Any] = {
        "stroke_color": palette["primary"],
        "marker_size": 7.0,
        "solid_dasharray": "none",
        "dashed_dasharray": "6,4",
        "line_cap": "round",
        "line_join": "round",
    }
    token_sources["connectors.stroke_color"] = "derived_from_primary"
    for k in connectors:
        if k != "stroke_color":
            token_sources[f"connectors.{k}"] = "default"

    layout_rules: dict[str, Any] = {
        "default_orientation": "horizontal",
        "preserve_per_figure_orientation": True,
        "preserve_node_counts": True,
        "preserve_scientific_labels": True,
    }
    for k in layout_rules:
        token_sources[f"layout_rules.{k}"] = "default"

    semantic_roles: dict[str, dict[str, str]] = {}

    def _set_primary(nh: str, src_tag: str) -> None:
        palette["primary"] = nh
        token_sources["palette.primary"] = src_tag
        if token_sources.get("connectors.stroke_color") in {"default", "derived_from_primary"}:
            connectors["stroke_color"] = nh
            token_sources["connectors.stroke_color"] = "derived_from_primary"

    def _merge_role(role_name: str, partial_role: dict[str, Any] | str, src_tag: str) -> None:
        rn = str(role_name).strip()
        if not rn:
            return
        cur_r = semantic_roles.get(rn, {})
        if isinstance(partial_role, str):
            nh = normalize_hex_color(partial_role)
            if not nh:
                return
            had_explicit_fill = token_sources.get(f"semantic_roles.{rn}.fill") in {"existing_style_config", "explicit_case_rules"} and src_tag != "explicit_case_rules"
            cur_r["stroke"] = nh
            token_sources[f"semantic_roles.{rn}.stroke"] = src_tag
            if not had_explicit_fill:
                cur_r["fill"] = lighten_hex(nh, 0.87)
                token_sources[f"semantic_roles.{rn}.fill"] = f"derived_{src_tag}"
            cur_r.setdefault("text_color", typography["text_color"])
            cur_r["badge_color"] = nh
            semantic_roles[rn] = cur_r
            return

        if isinstance(partial_role, dict):
            stroke_raw = partial_role.get("stroke") or partial_role.get("border") or partial_role.get("color")
            fill_raw = partial_role.get("fill") or partial_role.get("bg") or partial_role.get("background")
            txt_raw = partial_role.get("text_color") or partial_role.get("text")
            badge_raw = partial_role.get("badge_color") or partial_role.get("badge")

            stroke_nh = normalize_hex_color(stroke_raw)
            fill_nh = normalize_hex_color(fill_raw)
            txt_nh = normalize_hex_color(txt_raw)
            badge_nh = normalize_hex_color(badge_raw)

            if stroke_nh:
                cur_r["stroke"] = stroke_nh
                token_sources[f"semantic_roles.{rn}.stroke"] = src_tag
                # Re-derive fill ONLY if fill wasn't explicitly set in this block AND wasn't explicitly pinned earlier
                if not fill_nh and token_sources.get(f"semantic_roles.{rn}.fill", "default").startswith(("default", "derived_")):
                    cur_r["fill"] = lighten_hex(stroke_nh, 0.87)
                    token_sources[f"semantic_roles.{rn}.fill"] = f"derived_{src_tag}"
                if not badge_nh and token_sources.get(f"semantic_roles.{rn}.badge_color", "default").startswith(("default", "derived_")):
                    cur_r["badge_color"] = stroke_nh
                    token_sources[f"semantic_roles.{rn}.badge_color"] = f"derived_{src_tag}"
            if fill_nh:
                cur_r["fill"] = fill_nh
                token_sources[f"semantic_roles.{rn}.fill"] = src_tag
            if txt_nh:
                cur_r["text_color"] = txt_nh
                token_sources[f"semantic_roles.{rn}.text_color"] = src_tag
            if badge_nh:
                cur_r["badge_color"] = badge_nh
                token_sources[f"semantic_roles.{rn}.badge_color"] = src_tag

            # Fill any still-missing sibling defaults without clobbering existing values
            base_s = cur_r.get("stroke") or palette["primary"]
            cur_r.setdefault("stroke", base_s)
            cur_r.setdefault("fill", lighten_hex(base_s, 0.87))
            cur_r.setdefault("text_color", typography["text_color"])
            cur_r.setdefault("badge_color", base_s)
            semantic_roles[rn] = cur_r

    # Layer 1: Reference SVG / PNG mining
    for ref_file in discovered_ref_files:
        ext = ref_file.suffix.lower()
        mined = extract_style_from_svg(ref_file) if ext == ".svg" else extract_style_from_raster(ref_file)
        if not mined:
            continue
        provenance["reference_figure"] = str(ref_file)
        if mined.get("canvas_bg"):
            palette["canvas_bg"] = mined["canvas_bg"]
            token_sources["palette.canvas_bg"] = "reference_figure"
        cols = mined.get("extracted_palette") or []
        if len(cols) >= 1:
            _set_primary(cols[0], "reference_figure")
        if len(cols) >= 2:
            palette["secondary"] = cols[1]
            token_sources["palette.secondary"] = "reference_figure"
        if len(cols) >= 3:
            palette["accent"] = cols[2]
            token_sources["palette.accent"] = "reference_figure"
        if len(cols) >= 4:
            palette["success"] = cols[3]
            token_sources["palette.success"] = "reference_figure"
        if mined.get("font_family"):
            typography["font_family"] = mined["font_family"]
            token_sources["typography.font_family"] = "reference_figure"
        if mined.get("node_label_size"):
            typography["node_label_size"] = float(mined["node_label_size"])
            token_sources["typography.node_label_size"] = "reference_figure"
        if mined.get("title_size"):
            typography["title_size"] = float(mined["title_size"])
            token_sources["typography.title_size"] = "reference_figure"
        if mined.get("stroke_width"):
            sw = float(mined["stroke_width"])
            geometry["node_stroke_width"] = sw
            geometry["connector_stroke_width"] = sw
            token_sources["geometry.node_stroke_width"] = "reference_figure"
            token_sources["geometry.connector_stroke_width"] = "reference_figure"
        if mined.get("corner_radius") is not None:
            geometry["corner_radius"] = float(mined["corner_radius"])
            token_sources["geometry.corner_radius"] = "reference_figure"

    # Layer 2: Pre-existing reusable style_config from /input (continuation cases)
    if isinstance(existing_style_cfg, dict) and existing_style_cfg:
        provenance["reused_style_config"] = "input_style_config"
        prev_src_map = existing_style_cfg.get("token_sources") if isinstance(existing_style_cfg.get("token_sources"), dict) else {}
        if isinstance(existing_style_cfg.get("palette"), dict):
            for k, v in existing_style_cfg["palette"].items():
                nh = normalize_hex_color(v)
                if nh:
                    if k == "primary":
                        _set_primary(nh, "existing_style_config")
                    else:
                        palette[k] = nh
                        token_sources[f"palette.{k}"] = "existing_style_config"
        if isinstance(existing_style_cfg.get("typography"), dict):
            for k, v in existing_style_cfg["typography"].items():
                if v is not None and k in typography:
                    typography[k] = v
                    token_sources[f"typography.{k}"] = "existing_style_config"
        if isinstance(existing_style_cfg.get("geometry"), dict):
            for k, v in existing_style_cfg["geometry"].items():
                if v is not None and k in geometry:
                    geometry[k] = float(parse_numeric_px(v, float(geometry[k])))
                    token_sources[f"geometry.{k}"] = "existing_style_config"
        if isinstance(existing_style_cfg.get("connectors"), dict):
            for k, v in existing_style_cfg["connectors"].items():
                if v is not None and k in connectors:
                    if k == "stroke_color":
                        nh = normalize_hex_color(v)
                        if nh:
                            connectors["stroke_color"] = nh
                            # Keep derived status if it simply matched inherited primary and wasn't pinned separately
                            was_derived = prev_src_map.get("connectors.stroke_color") == "derived_from_primary" or nh == palette["primary"]
                            token_sources["connectors.stroke_color"] = "derived_from_primary" if was_derived else "existing_style_config"
                    elif k == "marker_size":
                        connectors[k] = float(parse_numeric_px(v, float(connectors[k])))
                        token_sources[f"connectors.{k}"] = "existing_style_config"
                    else:
                        connectors[k] = v
                        token_sources[f"connectors.{k}"] = "existing_style_config"
        if isinstance(existing_style_cfg.get("layout_rules"), dict):
            for k, v in existing_style_cfg["layout_rules"].items():
                if v is not None and k in layout_rules:
                    layout_rules[k] = v
                    token_sources[f"layout_rules.{k}"] = "existing_style_config"
        if isinstance(existing_style_cfg.get("semantic_roles"), dict):
            for rk, rv in existing_style_cfg["semantic_roles"].items():
                _merge_role(str(rk), rv, "existing_style_config")

    # Layer 3: Explicit style rules in case.json (covering ALL documented knobs!)
    style_blocks = [
        case_data.get(k)
        for k in ("style_rules", "style_config", "style", "visual_style", "reference_style", "theme")
        if isinstance(case_data.get(k), dict)
    ]
    for sb in style_blocks:
        provenance["explicit_case_rules"] = "case.json"
        pal_src = sb.get("palette") or sb.get("colors") or sb
        if isinstance(pal_src, dict):
            for k in (
                "primary", "secondary", "accent", "success", "highlight", "danger",
                "neutral_stroke", "neutral_fill", "canvas_bg", "background", "text_primary", "text_secondary",
            ):
                if k in pal_src:
                    nh = normalize_hex_color(pal_src[k])
                    if nh:
                        dst_k = "canvas_bg" if k == "background" else k
                        if dst_k == "primary":
                            _set_primary(nh, "explicit_case_rules")
                        else:
                            palette[dst_k] = nh
                            token_sources[f"palette.{dst_k}"] = "explicit_case_rules"

        role_src = sb.get("semantic_roles") or sb.get("role_colors") or sb.get("entity_colors") or sb.get("object_colors")
        if isinstance(role_src, dict):
            for rk, rv in role_src.items():
                _merge_role(str(rk), rv, "explicit_case_rules")

        typo_src = sb.get("typography") or sb.get("font") or sb
        if isinstance(typo_src, dict):
            ff = typo_src.get("font_family") or typo_src.get("family") or sb.get("font_family")
            if isinstance(ff, str) and ff.strip():
                typography["font_family"] = ff.strip()
                token_sources["typography.font_family"] = "explicit_case_rules"
            for tk, dst_k in (
                ("title_size", "title_size"),
                ("stage_header_size", "stage_header_size"),
                ("node_label_size", "node_label_size"),
                ("label_size", "node_label_size"),
                ("font_size", "node_label_size"),
                ("sublabel_size", "sublabel_size"),
                ("edge_label_size", "edge_label_size"),
                ("annotation_size", "annotation_size"),
                ("title_weight", "title_weight"),
                ("label_weight", "label_weight"),
                ("body_weight", "body_weight"),
                ("text_color", "text_color"),
            ):
                if tk in typo_src and typo_src[tk] is not None:
                    if dst_k == "text_color":
                        nh = normalize_hex_color(typo_src[tk])
                        if nh:
                            typography["text_color"] = nh
                            token_sources["typography.text_color"] = "explicit_case_rules"
                    elif dst_k.endswith("_weight"):
                        typography[dst_k] = str(typo_src[tk]).strip()
                        token_sources[f"typography.{dst_k}"] = "explicit_case_rules"
                    else:
                        typography[dst_k] = parse_numeric_px(typo_src[tk], float(typography[dst_k]))
                        token_sources[f"typography.{dst_k}"] = "explicit_case_rules"
        elif isinstance(typo_src, str) and typo_src.strip():
            typography["font_family"] = typo_src.strip()
            token_sources["typography.font_family"] = "explicit_case_rules"

        geom_src = sb.get("geometry") or sb.get("strokes") or sb
        if isinstance(geom_src, dict):
            if "stroke_width" in geom_src and geom_src["stroke_width"] is not None:
                sw = parse_numeric_px(geom_src["stroke_width"], float(geometry["node_stroke_width"]))
                geometry["node_stroke_width"] = sw
                geometry["connector_stroke_width"] = sw
                token_sources["geometry.node_stroke_width"] = "explicit_case_rules"
                token_sources["geometry.connector_stroke_width"] = "explicit_case_rules"
            for gk in (
                "node_stroke_width",
                "connector_stroke_width",
                "container_stroke_width",
                "corner_radius",
                "rx",
                "icon_box_size",
                "node_min_width",
                "node_min_height",
                "node_gap_x",
                "node_gap_y",
                "canvas_padding",
            ):
                if gk in geom_src and geom_src[gk] is not None:
                    dst = "corner_radius" if gk == "rx" else gk
                    geometry[dst] = parse_numeric_px(geom_src[gk], float(geometry[dst]))
                    token_sources[f"geometry.{dst}"] = "explicit_case_rules"

        conn_src = sb.get("connectors")
        if isinstance(conn_src, dict):
            if conn_src.get("stroke_color"):
                nh = normalize_hex_color(conn_src["stroke_color"])
                if nh:
                    connectors["stroke_color"] = nh
                    token_sources["connectors.stroke_color"] = "explicit_case_rules"
            for ck in ("marker_size", "solid_dasharray", "dashed_dasharray", "line_cap", "line_join"):
                if ck in conn_src and conn_src[ck] is not None:
                    connectors[ck] = parse_numeric_px(conn_src[ck], float(connectors[ck])) if ck == "marker_size" else conn_src[ck]
                    token_sources[f"connectors.{ck}"] = "explicit_case_rules"

        lr_src = sb.get("layout_rules")
        if isinstance(lr_src, dict):
            for lk in ("default_orientation", "preserve_per_figure_orientation", "preserve_node_counts", "preserve_scientific_labels"):
                if lk in lr_src and lr_src[lk] is not None:
                    layout_rules[lk] = lr_src[lk]
                    token_sources[f"layout_rules.{lk}"] = "explicit_case_rules"

        ori = sb.get("orientation") or sb.get("layout_orientation")
        if isinstance(ori, str) and ori.strip():
            ol = ori.strip().lower()
            if ol in {"horizontal", "lr", "left-to-right", "row"}:
                layout_rules["default_orientation"] = "horizontal"
                token_sources["layout_rules.default_orientation"] = "explicit_case_rules"
            elif ol in {"vertical", "tb", "top-to-bottom", "column"}:
                layout_rules["default_orientation"] = "vertical"
                token_sources["layout_rules.default_orientation"] = "explicit_case_rules"
            elif ol in {"grid", "matrix", "2d"}:
                layout_rules["default_orientation"] = "grid"
                token_sources["layout_rules.default_orientation"] = "explicit_case_rules"

    # Top-level `case_data["layout_orientation"]` / `case_data["layout_rules"]`
    if isinstance(case_data.get("layout_rules"), dict):
        for lk, lv in case_data["layout_rules"].items():
            if lk in layout_rules and lv is not None:
                layout_rules[lk] = lv
                token_sources[f"layout_rules.{lk}"] = "explicit_case_rules"
    if isinstance(case_data.get("layout_orientation"), str) and case_data["layout_orientation"].strip():
        ol = case_data["layout_orientation"].strip().lower()
        layout_rules["default_orientation"] = "vertical" if ol in {"vertical", "tb", "column"} else ("grid" if ol in {"grid", "matrix", "2d"} else "horizontal")
        token_sources["layout_rules.default_orientation"] = "explicit_case_rules"

    # Layer 4: Prose fallback only for tokens still at default
    if task_md and "explicit_case_rules" not in provenance:
        prose_hexes = [f"#{m.upper()}" for m in re.findall(r"#([0-9a-fA-F]{6})\b", task_md)]
        if prose_hexes and token_sources["palette.primary"] == "default":
            provenance["prose_task_md_colors"] = "task.md"
            _set_primary(prose_hexes[0], "prose_task_md")
            if len(prose_hexes) >= 2 and token_sources["palette.secondary"] == "default":
                palette["secondary"] = prose_hexes[1]
                token_sources["palette.secondary"] = "prose_task_md"
            if len(prose_hexes) >= 3 and token_sources["palette.accent"] == "default":
                palette["accent"] = prose_hexes[2]
                token_sources["palette.accent"] = "prose_task_md"
        if token_sources["layout_rules.default_orientation"] == "default":
            if re.search(r"\b(vertical\s+layout|top-to-bottom)\b|纵向布局|上下排布", task_md, re.IGNORECASE):
                layout_rules["default_orientation"] = "vertical"
                token_sources["layout_rules.default_orientation"] = "prose_task_md"
            elif re.search(r"\b(horizontal\s+layout|left-to-right)\b|横向布局|左右排布", task_md, re.IGNORECASE):
                layout_rules["default_orientation"] = "horizontal"
                token_sources["layout_rules.default_orientation"] = "prose_task_md"

    connectors["stroke_color"] = normalize_hex_color(connectors.get("stroke_color")) or palette["primary"]

    # Seed standard semantic roles only if absent (or update default-seeded roles when palette changed!)
    default_role_seeds = {
        "substrate": palette["secondary"],
        "reactant": palette["secondary"],
        "input": palette["secondary"],
        "catalyst": palette["primary"],
        "active_site": palette["primary"],
        "module": palette["primary"],
        "intermediate": palette["accent"],
        "transition": palette["accent"],
        "condition": palette["accent"],
        "product": palette["success"],
        "output": palette["success"],
        "highlight": palette["highlight"],
        "control": palette["neutral_stroke"],
        "default": palette["primary"],
    }
    for rname, base_c in default_role_seeds.items():
        if rname not in semantic_roles:
            semantic_roles[rname] = {
                "stroke": base_c,
                "fill": lighten_hex(base_c, 0.87),
                "text_color": typography["text_color"],
                "badge_color": base_c,
            }
            token_sources[f"semantic_roles.{rname}.stroke"] = "derived_palette_seed"
            token_sources[f"semantic_roles.{rname}.fill"] = "derived_palette_seed"

    inherited_style_id = (
        str(existing_style_cfg["style_id"])
        if isinstance(existing_style_cfg, dict) and existing_style_cfg.get("style_id")
        else None
    )
    return {
        "schema_version": "2.0",
        "style_id": str(case_data.get("style_id") or inherited_style_id or f"{case_data.get('case_id', 'series')}-unified-style"),
        "source_provenance": provenance,
        "token_sources": token_sources,
        "palette": palette,
        "semantic_roles": semantic_roles,
        "typography": typography,
        "geometry": geometry,
        "connectors": connectors,
        "layout_rules": layout_rules,
    }


def register_object_roles_into_style(style_cfg: dict[str, Any], object_types: list[str]) -> None:
    roles = style_cfg.setdefault("semantic_roles", {})
    txt_c = style_cfg.get("typography", {}).get("text_color", "#0F172A")
    cycle_idx = 0
    for obj in object_types:
        key = str(obj).strip()
        if not key or key in roles:
            continue
        kl = key.lower()
        matched_color: str | None = None
        for existing_k, existing_v in roles.items():
            if existing_k in kl or kl in existing_k:
                matched_color = existing_v.get("stroke")
                break
        if not matched_color:
            matched_color = ROLE_COLOR_CYCLE[cycle_idx % len(ROLE_COLOR_CYCLE)]
            cycle_idx += 1
        roles[key] = {
            "stroke": matched_color,
            "fill": lighten_hex(matched_color, 0.87),
            "text_color": txt_c,
            "badge_color": matched_color,
        }


# ---------------------------------------------------------------------------
# Asset Catalog & Scoped Bindings (Series Default vs Stage Override vs Node Override)
# ---------------------------------------------------------------------------


def match_builtin_key(hint: str, builtins: dict[str, dict[str, Any]]) -> str:
    hl = hint.lower()
    keyword_map = [
        (("catalyst", "nano", "particle", "active", "催化", "纳米", "活性"), "catalyst"),
        (("substrate", "reactant", "feed", "precursor", "底物", "反应物", "原料", "前驱"), "substrate"),
        (("intermediate", "transition", "adsorb", "中间体", "过渡态", "吸附"), "intermediate"),
        (("product", "target", "yield", "output", "产物", "生成物"), "product"),
        (("cell", "vesicle", "organelle", "bacteria", "细胞", "囊泡", "菌"), "cell"),
        (("receptor", "antibody", "protein", "ligand", "enzyme", "受体", "蛋白", "抗体", "酶", "配体"), "receptor"),
        (("electrode", "anode", "cathode", "sei", "membrane", "电极", "阳极", "阴极", "界面", "隔膜"), "electrode"),
        (("ion", "charge", "electron", "proton", "li+", "na+", "h+", "离子", "电子", "质子", "电荷"), "ion"),
        (("reactor", "flask", "vessel", "chamber", "furnace", "反应器", "烧瓶", "腔室"), "reactor"),
        (("sensor", "detector", "spectra", "monitor", "传感器", "检测", "表征", "光谱"), "sensor"),
    ]
    for kws, bkey in keyword_map:
        if any(kw in hl for kw in kws) and bkey in builtins:
            return bkey
    return "module"


def build_asset_catalog(
    case_data: dict[str, Any],
    style_cfg: dict[str, Any],
    base_dirs: list[Path],
    res_manifest: dict[str, Any],
    discovered_ref_svgs: list[Path],
    existing_asset_map: dict[str, Any] | None = None,
    mapping_declaring_dir: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Build unified asset `<symbol>` catalog resolving prior assets relative to `mapping_declaring_dir` first."""
    pal = style_cfg["palette"]
    builtins = build_builtin_symbols(pal["primary"], pal["secondary"], pal["accent"])
    catalog: dict[str, dict[str, Any]] = {}
    res_paths = res_manifest.get("resolved_paths", {}) if isinstance(res_manifest, dict) else {}
    prior_search_dirs = ([mapping_declaring_dir] if mapping_declaring_dir else []) + list(base_dirs)

    imported_ids: set[str] = set()
    if isinstance(existing_asset_map, dict):
        prev_cat = existing_asset_map.get("asset_catalog") or existing_asset_map.get("assets")
        if isinstance(prev_cat, dict):
            for aid, entry in prev_cat.items():
                if not isinstance(entry, dict):
                    continue
                if entry.get("svg_symbol_xml"):
                    cloned_e = copy.deepcopy(entry)
                    cloned_e.setdefault("definition_sha256", _canonical_symbol_hash(str(entry["svg_symbol_xml"])))
                    catalog[str(aid)] = cloned_e
                    imported_ids.add(str(aid))
                elif entry.get("source_path"):
                    rp = _resolve_input_path(entry["source_path"], prior_search_dirs, res_paths)
                    if rp and rp.is_file():
                        comp = (
                            compile_svg_file_to_symbol(rp, str(aid), str(entry.get("scientific_meaning") or ""))
                            if rp.suffix.lower() == ".svg"
                            else compile_raster_file_to_symbol(rp, str(aid), str(entry.get("scientific_meaning") or ""))
                        )
                        if comp:
                            comp["aliases"] = sorted(set(comp.get("aliases", []) + [str(x) for x in entry.get("aliases", [])]))
                            catalog[str(aid)] = comp
                            imported_ids.add(str(aid))

    for rsvg in discovered_ref_svgs:
        for aid, entry in extract_reference_symbols(rsvg).items():
            catalog.setdefault(aid, entry)

    for bdir in base_dirs:
        for subname in ("assets", "icons", "materials", "symbols", "elements", "library"):
            adir = bdir / subname
            if adir.is_dir():
                for f in sorted(adir.rglob("*")):
                    if not f.is_file():
                        continue
                    aid = f.stem
                    if aid in imported_ids:
                        continue
                    if f.suffix.lower() == ".svg":
                        comp = compile_svg_file_to_symbol(f, aid)
                        if comp:
                            catalog.setdefault(aid, comp)
                    elif f.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
                        comp = compile_raster_file_to_symbol(f, aid)
                        if comp:
                            catalog.setdefault(aid, comp)

    raw_assets = (
        case_data.get("assets")
        or case_data.get("asset_library")
        or case_data.get("available_assets")
        or case_data.get("materials")
    )
    items: list[dict[str, Any]] = []
    if isinstance(raw_assets, list):
        for it in raw_assets:
            if isinstance(it, dict):
                items.append(it)
            elif isinstance(it, str):
                items.append({"path": it, "asset_id": Path(it).stem})
    elif isinstance(raw_assets, dict):
        for k, v in raw_assets.items():
            if isinstance(v, dict):
                d = copy.deepcopy(v)
                d.setdefault("asset_id", k)
                items.append(d)
            elif isinstance(v, str):
                items.append({"asset_id": k, "path": v})

    for it in items:
        aid = str(it.get("asset_id") or it.get("id") or it.get("name") or it.get("object_type") or "").strip()
        p_raw = it.get("path") or it.get("file") or it.get("svg") or it.get("icon") or it.get("src")
        meaning = str(it.get("scientific_meaning") or it.get("meaning") or it.get("description") or it.get("label") or "")
        aliases = [str(x) for x in (it.get("aliases") or it.get("keywords") or []) if x]
        for extra_k in ("object_type", "role", "category", "label", "name"):
            if it.get(extra_k):
                aliases.append(str(it[extra_k]))
        resolved = _resolve_input_path(p_raw, base_dirs, res_paths) if p_raw else None
        if resolved and resolved.is_file():
            if not aid:
                aid = resolved.stem
            # Respect confirmed imported asset unless `override: true` or `p_raw` was explicitly declared in this case
            comp = (
                compile_svg_file_to_symbol(resolved, aid, meaning)
                if resolved.suffix.lower() == ".svg"
                else compile_raster_file_to_symbol(resolved, aid, meaning)
            )
            if comp:
                comp["aliases"] = sorted(set(comp.get("aliases", []) + aliases + [aid]))
                if it.get("object_type"):
                    comp["object_type"] = str(it["object_type"])
                catalog[aid] = comp
                continue

        if not aid:
            continue
        if isinstance(it.get("svg_xml"), str) and "<" in it["svg_xml"]:
            sym_id = f"asset-{slugify_id(aid)}"
            vb = str(it.get("viewBox") or "0 0 48 48")
            xml_str = f'<symbol id="{sym_id}" viewBox="{vb}">{it["svg_xml"]}</symbol>'
            catalog[aid] = {
                "asset_id": aid,
                "symbol_id": sym_id,
                "source_kind": "inline_case_svg",
                "source_path": "case.json#inline",
                "viewBox": vb,
                "preserveAspectRatio": "xMidYMid meet",
                "scientific_meaning": meaning or aid,
                "aliases": sorted(set(aliases + [aid])),
                "color_mode": "preserve_intrinsic",
                "definition_sha256": _canonical_symbol_hash(xml_str),
                "svg_symbol_xml": xml_str,
            }
        elif aid not in catalog and not p_raw:
            matched_builtin = match_builtin_key(aid + " " + meaning + " " + " ".join(aliases), builtins)
            b_entry = copy.deepcopy(builtins[matched_builtin])
            sym_id = f"asset-{slugify_id(aid)}"
            b_entry["asset_id"] = aid
            b_entry["symbol_id"] = sym_id
            b_entry["scientific_meaning"] = meaning or b_entry["scientific_meaning"]
            b_entry["aliases"] = sorted(set(aliases + [aid]))
            b_entry["svg_symbol_xml"] = re.sub(r'id="[^"]+"', f'id="{sym_id}"', b_entry["svg_symbol_xml"], count=1)
            b_entry["definition_sha256"] = _canonical_symbol_hash(b_entry["svg_symbol_xml"])
            catalog[aid] = b_entry

    for b_key, b_val in builtins.items():
        catalog.setdefault(b_key, b_val)

    return catalog


def extract_scoped_inherited_bindings(existing_asset_map: dict[str, Any] | None) -> dict[str, Any]:
    """Extract scoped bindings without letting stage-local or node-local overrides clobber series defaults!"""
    series_defaults: dict[str, str] = {}
    stage_overrides: dict[str, dict[str, str]] = {}
    node_overrides: dict[str, str] = {}

    if not isinstance(existing_asset_map, dict):
        return {"series_defaults": series_defaults, "stage_overrides": stage_overrides, "node_overrides": node_overrides}

    explicit_map = existing_asset_map.get("object_asset_bindings")
    if isinstance(explicit_map, dict):
        for k, v in explicit_map.items():
            if k and v:
                series_defaults[str(k).strip().lower()] = str(v).strip()

    raw_stage_ov = existing_asset_map.get("stage_object_bindings")
    if isinstance(raw_stage_ov, dict):
        for fid, smap in raw_stage_ov.items():
            if isinstance(smap, dict):
                stage_overrides[str(fid)] = {str(k).strip().lower(): str(v).strip() for k, v in smap.items() if k and v}

    # Count stage frequencies only to infer series defaults when top-level `object_asset_bindings` was absent
    inferred_counts: dict[str, Counter[str]] = {}
    for sm in existing_asset_map.get("stage_mappings") or []:
        if not isinstance(sm, dict):
            continue
        fid = str(sm.get("figure_id") or "")
        st_local = stage_overrides.setdefault(fid, {}) if fid else {}
        for ra in sm.get("required_assets") or []:
            if isinstance(ra, dict) and ra.get("object_type") and ra.get("asset_id"):
                ot = str(ra["object_type"]).strip().lower()
                aid = str(ra["asset_id"]).strip()
                inferred_counts.setdefault(ot, Counter())[aid] += 1
                if ra.get("scope") == "stage_override" or (ot in series_defaults and series_defaults[ot] != aid):
                    if fid:
                        st_local[ot] = aid
        for nb in sm.get("node_bindings") or []:
            if not isinstance(nb, dict):
                continue
            nid = str(nb.get("node_id") or nb.get("id") or "")
            allocs = nb.get("asset_allocations")
            if isinstance(allocs, list) and allocs:
                first_aid = str(allocs[0].get("asset_id") or "")
                if fid and nid and first_aid:
                    node_overrides[f"{fid}::{nid}"] = first_aid
            elif nb.get("asset_id") and fid and nid:
                node_overrides[f"{fid}::{nid}"] = str(nb["asset_id"])

    for ot, cnt_map in inferred_counts.items():
        if ot not in series_defaults and cnt_map:
            series_defaults[ot] = cnt_map.most_common(1)[0][0]

    return {
        "series_defaults": series_defaults,
        "stage_overrides": {k: v for k, v in stage_overrides.items() if v},
        "node_overrides": node_overrides,
    }


def extract_inherited_object_bindings(existing_asset_map: dict[str, Any] | None) -> dict[str, str]:
    return extract_scoped_inherited_bindings(existing_asset_map)["series_defaults"]


def resolve_asset_for_object(
    object_type_or_label: str,
    explicit_asset_id: str | None,
    catalog: dict[str, dict[str, Any]],
    inherited_bindings: dict[str, str] | None = None,
    diagnostics: list[str] | None = None,
    stage_bindings: dict[str, str] | None = None,
    strict_explicit: bool = False,
) -> str:
    """Resolve `asset_id` honoring explicit ID -> stage override -> series default -> external alias -> built-in.

    When `strict_explicit=True` and an explicit `asset_id` is not in `catalog`, preserves the unknown ID and
    records a diagnostic instead of silently substituting a built-in icon!
    """
    if explicit_asset_id:
        exp = str(explicit_asset_id).strip()
        if exp in catalog:
            return exp
        slug_exp = slugify_id(exp)
        hits = [k for k, entry in catalog.items()
                if slugify_id(k) == slug_exp or exp in entry.get("aliases", [])]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            if diagnostics is not None:
                diagnostics.append(f"Ambiguous asset alias {exp!r}. Use an exact ID from {hits}.")
            return exp
        if stage_bindings and exp.lower() in stage_bindings and stage_bindings[exp.lower()] in catalog:
            return stage_bindings[exp.lower()]
        if inherited_bindings and exp.lower() in inherited_bindings and inherited_bindings[exp.lower()] in catalog:
            return inherited_bindings[exp.lower()]
        if diagnostics is not None:
            diagnostics.append(f"Unresolved explicit asset_id '{exp}' for object '{object_type_or_label}'.")
        if strict_explicit:
            return exp

    probe = (object_type_or_label or "").strip().lower()
    if stage_bindings and probe in stage_bindings and stage_bindings[probe] in catalog:
        return stage_bindings[probe]
    if inherited_bindings and probe in inherited_bindings and inherited_bindings[probe] in catalog:
        return inherited_bindings[probe]
    if probe in catalog:
        return probe
    if stage_bindings:
        for bk, b_aid in stage_bindings.items():
            if len(bk) >= 3 and bk in probe and b_aid in catalog:
                return b_aid
    if inherited_bindings:
        for bk, b_aid in inherited_bindings.items():
            if len(bk) >= 3 and bk in probe and b_aid in catalog:
                return b_aid

    for prefer_external in (True, False):
        for exact_only in (True, False):
            for k, entry in catalog.items():
                is_builtin = entry.get("source_kind") == "builtin_vector"
                if prefer_external and is_builtin:
                    continue
                aliases = [str(a).lower() for a in entry.get("aliases", [])] + [k.lower()]
                if exact_only:
                    if probe in aliases:
                        return k
                else:
                    if any((len(a) >= 3 and a in probe) or (len(probe) >= 3 and probe in a) for a in aliases):
                        return k
    return match_builtin_key(probe, catalog)


# ---------------------------------------------------------------------------
# Pre-Mutation Immutable Source Evidence Freezer (`frozen_source_evidence.json`)
# ---------------------------------------------------------------------------


def analyze_svg_structure_for_evidence(svg_path: Path) -> dict[str, Any]:
    """Parse an existing SVG non-destructively before any mutation to freeze semantic nodes, directed edges,
    exact visible label run multisets, protected plot/scientific layers, and layout orientation.
    """
    tree = ET.parse(svg_path)
    root = tree.getroot()
    cascaded, parent_map = compute_cascaded_styles(root)
    bboxes, world_mats, _ = compute_world_geometry(root, cascaded)

    vb_x, vb_y, canvas_w, canvas_h = parse_viewbox(
        root.get("viewBox"),
        parse_numeric_px(root.get("width"), 800.0),
        parse_numeric_px(root.get("height"), 400.0),
    )
    canvas_area = max(1.0, canvas_w * canvas_h)

    text_elems: list[ET.Element] = []
    label_runs: list[str] = []
    primary_shapes: list[ET.Element] = []
    tiny_polys: list[ET.Element] = []
    line_candidates: list[ET.Element] = []
    protected_layers: list[dict[str, Any]] = []
    unrelated_uses: list[dict[str, Any]] = []

    for elem in root.iter():
        if elem is root or is_element_effectively_hidden(elem, cascaded, parent_map):
            continue
        tag = local_tag(elem)
        if tag == "tspan":
            continue
        bb = bboxes.get(elem)
        eff = cascaded.get(elem, {})
        eid = elem.get("id") or ""
        cls = elem.get("class") or ""
        hint = f"{eid} {cls} {elem.get('data-role') or ''} {elem.get('data-object-type') or ''}".strip()

        if tag == "text":
            raw_txt = re.sub(r"\s+", " ", "".join(elem.itertext()).strip())
            if raw_txt:
                text_elems.append(elem)
                label_runs.append(raw_txt)
            continue

        if tag == "use":
            href = (elem.get("href") or elem.get(f"{{{XLINK_NS}}}href") or elem.get("xlink:href") or "").strip()
            is_managed = "sci-asset-instance" in cls.split() or bool(elem.get("data-asset-id"))
            if not is_managed:
                unrelated_uses.append({"id": eid, "href": href, "bbox": list(bb) if bb else None})
            continue

        if tag == "image":
            # Embedded plot/micrograph `<image>` is a protected data layer, NOT a flowchart node card!
            protected_layers.append(
                {
                    "kind": "embedded_image",
                    "id": eid,
                    "tag": "image",
                    "bbox": [round(v, 2) for v in bb] if bb else None,
                }
            )
            continue

        if _PLOT_TRACE_HINT_RE.search(hint):
            geom_sig = elem.get("points") or elem.get("d") or f"{elem.get('x1')},{elem.get('y1')}-{elem.get('x2')},{elem.get('y2')}"
            protected_layers.append(
                {
                    "kind": "scientific_plot_element",
                    "id": eid,
                    "tag": tag,
                    "stroke": normalize_hex_color(eff.get("stroke")),
                    "fill": normalize_hex_color(eff.get("fill")),
                    "geom_sha256": sha256_text(re.sub(r"\s+", " ", str(geom_sig).strip()))[:16],
                }
            )
            continue

        if tag in {"polygon", "path"} and bb is not None:
            bw, bh = bb[2] - bb[0], bb[3] - bb[1]
            if bw <= 18.0 and bh <= 18.0 and (bw * bh) <= 260.0:
                tiny_polys.append(elem)
                continue

        me = (eff.get("marker-end") or elem.get("marker-end") or "").strip().lower()
        ms = (eff.get("marker-start") or elem.get("marker-start") or "").strip().lower()
        has_real_marker = (bool(me) and me != "none") or (bool(ms) and ms != "none")
        explicit_conn = bool(_EXPLICIT_CONNECTOR_TOKEN_RE.search(hint)) or has_real_marker

        if tag in {"line", "polyline"} or explicit_conn:
            line_candidates.append(elem)
            continue

        if tag == "path":
            _, is_closed = sample_path_points(elem.get("d") or "")
            fill_raw = (eff.get("fill") or elem.get("fill") or "").strip().lower()
            if not is_closed and (fill_raw in {"", "none", "transparent"} or normalize_hex_color(fill_raw) is None):
                line_candidates.append(elem)
                continue

        if tag in SHAPE_TAGS and bb is not None:
            bw, bh = bb[2] - bb[0], bb[3] - bb[1]
            area_ratio = (bw * bh) / canvas_area
            if tag == "rect" and (area_ratio >= 0.85 or hint.lower() in {"bg", "background", "canvas", "sci-canvas-bg"}):
                continue
            if tag == "rect" and 0.24 <= area_ratio < 0.85 and (
                any(w in hint.lower() for w in ("stage", "panel", "group", "frame", "container")) or area_ratio >= 0.35
            ):
                continue
            # Do NOT promote small bare geometric circles/ellipses without node metadata or nearby label into card nodes!
            if tag in {"circle", "ellipse"} and bw < 48.0 and bh < 48.0 and not (elem.get("data-node-id") or elem.get("data-object-type")):
                par_g = parent_map.get(elem)
                if par_g is None or not (par_g.get("data-node-id") or par_g.get("data-object-type") or "sci-node" in (par_g.get("class") or "")):
                    protected_layers.append(
                        {
                            "kind": "bare_scientific_shape",
                            "id": eid,
                            "tag": tag,
                            "bbox": [round(v, 2) for v in bb],
                            "stroke": normalize_hex_color(eff.get("stroke")),
                            "fill": normalize_hex_color(eff.get("fill")),
                        }
                    )
                    continue
            if bw >= 20.0 and bh >= 20.0:
                primary_shapes.append(elem)

    # Group contained sub-shapes under outer card shapes
    semantic_nodes: list[dict[str, Any]] = []
    used_shapes: set[ET.Element] = set()
    for sh in sorted(primary_shapes, key=lambda e: (bboxes[e][2] - bboxes[e][0]) * (bboxes[e][3] - bboxes[e][1]), reverse=True):
        if sh in used_shapes:
            continue
        sbb = bboxes[sh]
        if any(
            sbb[0] >= prev["bbox"][0] - 3.0 and sbb[1] >= prev["bbox"][1] - 3.0 and sbb[2] <= prev["bbox"][2] + 3.0 and sbb[3] <= prev["bbox"][3] + 3.0
            for prev in semantic_nodes
        ):
            used_shapes.add(sh)
            continue
        used_shapes.add(sh)
        parent_g = parent_map.get(sh)
        node_group = parent_g if (parent_g is not None and parent_g is not root and local_tag(parent_g) == "g") else None
        if node_group is not None:
            gbb = bboxes.get(node_group, sbb)
            if (gbb[2] - gbb[0]) > (sbb[2] - sbb[0]) * 2.4 or (gbb[3] - gbb[1]) > (sbb[3] - sbb[1]) * 2.4:
                node_group = None

        assoc_texts: list[str] = []
        for te in text_elems:
            t_str = re.sub(r"\s+", " ", "".join(te.itertext()).strip())
            if not t_str:
                continue
            if node_group is not None and parent_map.get(te) is node_group:
                assoc_texts.append(t_str)
                continue
            tbb = bboxes.get(te)
            if tbb is not None:
                tcx, tcy = 0.5 * (tbb[0] + tbb[2]), 0.5 * (tbb[1] + tbb[3])
                if (sbb[0] - 18.0 <= tcx <= sbb[2] + 18.0) and (sbb[1] - 14.0 <= tcy <= sbb[3] + 30.0):
                    assoc_texts.append(t_str)

        nid = (
            (node_group.get("data-node-id") or node_group.get("id") if node_group is not None else None)
            or sh.get("data-node-id")
            or sh.get("id")
            or f"node_{len(semantic_nodes) + 1:02d}"
        )
        otype = (
            (node_group.get("data-object-type") or node_group.get("data-role") if node_group is not None else None)
            or sh.get("data-object-type")
            or sh.get("data-role")
            or ""
        )
        semantic_nodes.append(
            {
                "node_id": str(nid),
                "object_type": str(otype),
                "label": " ".join(assoc_texts).strip(),
                "bbox": [round(v, 2) for v in sbb],
                "center": [round(0.5 * (sbb[0] + sbb[2]), 2), round(0.5 * (sbb[1] + sbb[3]), 2)],
                "_group": node_group,
            }
        )

    detected_ori = infer_layout_orientation_from_nodes(
        [(n["center"][0], n["center"][1]) for n in semantic_nodes],
        default_ori="horizontal",
    )
    if detected_ori == "vertical":
        semantic_nodes.sort(key=lambda n: (round(n["center"][1] / 20.0), n["center"][0]))
    else:
        semantic_nodes.sort(key=lambda n: (round(n["center"][0] / 20.0), n["center"][1]))

    node_groups = {n["_group"] for n in semantic_nodes if n["_group"] is not None}

    def _inside_node_group(el: ET.Element) -> bool:
        cur = parent_map.get(el)
        while cur is not None and cur is not root:
            if cur in node_groups:
                return True
            cur = parent_map.get(cur)
        return False

    # Protect internal polylines/paths inside node cards (e.g. Raman traces, chemical bonds!)
    for cand in line_candidates:
        if _inside_node_group(cand):
            eff = cascaded.get(cand, {})
            geom_sig = cand.get("points") or cand.get("d") or f"{cand.get('x1')},{cand.get('y1')}-{cand.get('x2')},{cand.get('y2')}"
            protected_layers.append(
                {
                    "kind": "internal_node_curve",
                    "id": cand.get("id") or "",
                    "tag": local_tag(cand),
                    "stroke": normalize_hex_color(eff.get("stroke")),
                    "geom_sha256": sha256_text(re.sub(r"\s+", " ", str(geom_sig).strip()))[:16],
                }
            )

    # Extract directed edges between semantic nodes
    poly_centers = [
        (0.5 * (bboxes[tp][0] + bboxes[tp][2]), 0.5 * (bboxes[tp][1] + bboxes[tp][3]))
        for tp in tiny_polys
        if tp in bboxes and not _inside_node_group(tp)
    ]
    directed_edges: list[dict[str, Any]] = []
    for cand in line_candidates:
        if _inside_node_group(cand):
            continue
        ep_info = connector_endpoints_and_tangents_world(cand, world_mats.get(cand, IDENTITY_AFFINE))
        if ep_info is None or len(semantic_nodes) < 2:
            continue
        p1, p2, _, _ = ep_info
        n1_matches = [n["node_id"] for n in semantic_nodes if (n["bbox"][0] - 24 <= p1[0] <= n["bbox"][2] + 24 and n["bbox"][1] - 24 <= p1[1] <= n["bbox"][3] + 24)]
        n2_matches = [n["node_id"] for n in semantic_nodes if (n["bbox"][0] - 24 <= p2[0] <= n["bbox"][2] + 24 and n["bbox"][1] - 24 <= p2[1] <= n["bbox"][3] + 24)]
        if len(n1_matches) == 1 and len(n2_matches) == 1 and n1_matches[0] != n2_matches[0]:
            eff = cascaded.get(cand, {})
            me = (eff.get("marker-end") or cand.get("marker-end") or "").strip().lower()
            ms = (eff.get("marker-start") or cand.get("marker-start") or "").strip().lower()
            has_end_head = (bool(me) and me != "none") or any(math.hypot(pc[0] - p2[0], pc[1] - p2[1]) <= 18.0 for pc in poly_centers)
            has_start_head = (bool(ms) and ms != "none") or any(math.hypot(pc[0] - p1[0], pc[1] - p1[1]) <= 18.0 for pc in poly_centers)
            if has_start_head and not has_end_head:
                directed_edges.append({"from": n2_matches[0], "to": n1_matches[0], "directed": True, "bidirectional": False})
            elif has_end_head and has_start_head:
                directed_edges.append({"from": n1_matches[0], "to": n2_matches[0], "directed": True, "bidirectional": True})
            else:
                directed_edges.append({"from": n1_matches[0], "to": n2_matches[0], "directed": has_end_head, "bidirectional": False})

    for n in semantic_nodes:
        n.pop("_group", None)

    return {
        "source_path": str(svg_path),
        "source_sha256": sha256_bytes(svg_path.read_bytes()),
        "viewBox": [vb_x, vb_y, canvas_w, canvas_h],
        "detected_orientation": detected_ori,
        "node_count": len(semantic_nodes),
        "semantic_nodes": semantic_nodes,
        "directed_edges": directed_edges,
        "exact_label_runs": label_runs,
        "label_multiset": dict(Counter(label_runs)),
        "protected_layers": protected_layers,
        "unrelated_uses": unrelated_uses,
    }


def analyze_raster_for_evidence(raster_path: Path) -> dict[str, Any]:
    raw = raster_path.read_bytes()
    w, h = 0, 0
    try:
        from PIL import Image

        with Image.open(raster_path) as im:
            w, h = im.size
    except Exception:
        pass
    return {
        "source_path": str(raster_path),
        "source_sha256": sha256_bytes(raw),
        "width": w,
        "height": h,
        "detected_orientation": None,
        "node_count": None,
        "exact_label_runs": [],
        "label_multiset": {},
        "protected_layers": [{"kind": "full_raster_source", "width": w, "height": h, "sha256": sha256_bytes(raw)[:16]}],
    }


# ---------------------------------------------------------------------------
# Image-Gen Plan Compiler (Preserving `None` for Unknown Counts!)
# ---------------------------------------------------------------------------


def compile_image_gen_plan(
    figures_plan: list[dict[str, Any]],
    style_cfg: dict[str, Any],
    asset_catalog: dict[str, dict[str, Any]],
    res_manifest: dict[str, Any],
    ref_files: list[Path] | None = None,
    frozen_evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    pal = style_cfg["palette"]
    typo = style_cfg["typography"]
    geom = style_cfg["geometry"]
    style_anchor = (
        f"Flat clean vector-style scientific illustration on {pal['canvas_bg']} background; "
        f"locked hex palette primary={pal['primary']}, secondary={pal['secondary']}, accent={pal['accent']}, "
        f"neutral_fill={pal['neutral_fill']}; uniform {geom['node_stroke_width']}px rounded strokes "
        f"(corner_radius={geom['corner_radius']}px); consistent sans-serif typography ({typo['font_family']}); "
        f"zero decorative 3D clutter, zero watermark, exact scientific label preservation."
    )
    ev_by_fig = (frozen_evidence or {}).get("figures", {}) if isinstance(frozen_evidence, dict) else {}
    ref_paths = [str(p) for p in (ref_files or []) if p.is_file()]

    prompts: list[dict[str, Any]] = []
    for fig in figures_plan:
        fid = fig["figure_id"]
        ev = ev_by_fig.get(fid, {})
        ori = fig.get("layout_orientation") or ev.get("detected_orientation") or style_cfg["layout_rules"]["default_orientation"]
        reqs = fig.get("required_assets", [])
        nodes = fig.get("nodes", [])
        edges = fig.get("edges", [])
        labels = list(fig.get("preserve_labels") or ev.get("exact_label_runs") or [])
        # Keep unknown counts as `None` (NEVER turning unknown topology into `0` or `1`!)
        ncount: int | None = fig.get("expected_node_count")
        if ncount is None:
            ncount = len(nodes) if nodes else ev.get("node_count")

        asset_clauses = [
            f"{r['required_count']}x [{r['asset_id']}] ({asset_catalog.get(r['asset_id'], {}).get('source_path', 'canonical_symbol')}) for '{r.get('object_type', r['asset_id'])}'"
            for r in reqs
        ]
        node_clauses = [
            f"{nd.get('id')}: '{nd.get('label')}'"
            + (f" ({nd.get('sublabel')})" if nd.get("sublabel") else "")
            + f" [role={nd.get('role')}, asset={nd.get('asset_id')}x{nd.get('asset_count', 1)}]"
            for nd in nodes
        ]
        edge_clauses = [
            f"{ed.get('from')} -> {ed.get('to')}" + (f" [{ed.get('label')}]" if ed.get("label") else "")
            for ed in edges
        ]
        count_clause = f"exact node_count={ncount}" if ncount is not None else "preserve source scientific object count verbatim"
        prompt_text = (
            f"[STYLE ANCHOR] {style_anchor} "
            f"[LAYOUT LOCK] Orientation={ori}, {count_clause}. "
            f"[STAGE GRAPH] Nodes: {'; '.join(node_clauses) if node_clauses else 'preserve source figure topology'}. "
            f"Edges: {'; '.join(edge_clauses) if edge_clauses else 'preserve source figure connectors'}. "
            f"[ASSET LOCK] Reuse exact series assets: {'; '.join(asset_clauses) if asset_clauses else 'canonical series symbols'}. "
            f"[CONTENT LOCK] Preserve ALL verbatim scientific labels ({len(labels)}): {', '.join(labels)}."
        )
        prompts.append(
            {
                "figure_id": fid,
                "operation": fig.get("operation", "keep"),
                "action": fig.get("action"),
                "target_panel_source": fig.get("replacement_source") or fig.get("source_raster") or fig.get("source_svg"),
                "style_references": ref_paths,
                "layout_orientation": ori,
                "expected_node_count": ncount,
                "style_anchor": style_anchor,
                "nodes": nodes,
                "edges": edges,
                "preserve_labels": labels,
                "protected_regions": fig.get("protected_regions", []),
                "text_free_zones": fig.get("text_free_zones", []),
                "asset_references": [
                    {
                        "asset_id": r["asset_id"],
                        "object_type": r.get("object_type", r["asset_id"]),
                        "required_count": r["required_count"],
                        "source_path": asset_catalog.get(r["asset_id"], {}).get("source_path"),
                        "symbol_id": asset_catalog.get(r["asset_id"], {}).get("symbol_id"),
                    }
                    for r in reqs
                ],
                "compiled_prompt": prompt_text,
                "negative_prompt": "inconsistent colors, serif/handwritten font drift, altered node count, flipped layout orientation, hallucinated or misspelled chemical/scientific formulas, 3D photorealistic noise",
            }
        )
    return {
        "schema_version": "2.0",
        "selected_image_route": res_manifest.get("selected_image_route", "deterministic_svg_only"),
        "declared_image_gen_tools": res_manifest.get("image_gen_tools", []),
        "unsupported_descriptors": res_manifest.get("unsupported_descriptors", []),
        "execution_mode": (
            "hybrid_svg_and_declared_image_tool"
            if res_manifest.get("image_gen_tools")
            else "deterministic_editable_svg_and_high_dpi_png"
        ),
        "style_anchor": style_anchor,
        "style_references": ref_paths,
        "figure_prompts": prompts,
    }


# ---------------------------------------------------------------------------
# Full Role-Aware Discovery, Continuation Manifest Deduplication & 3-Pass Replacement
# ---------------------------------------------------------------------------


def _compact_catalog_summary(catalog: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Strip inline `svg_symbol_xml` / base64 blobs so `series_plan.json` stays compact and Agent-readable."""
    return {
        aid: {
            "asset_id": e["asset_id"],
            "symbol_id": e["symbol_id"],
            "source_kind": e["source_kind"],
            "source_path": e["source_path"],
            "viewBox": e["viewBox"],
            "preserveAspectRatio": e.get("preserveAspectRatio", "xMidYMid meet"),
            "scientific_meaning": e["scientific_meaning"],
            "aliases": e.get("aliases", []),
            "color_mode": e.get("color_mode", "preserve_intrinsic"),
            "definition_sha256": e.get("definition_sha256", ""),
        }
        for aid, e in catalog.items()
    }


def load_full_asset_catalog_for_plan(plan: dict[str, Any], plan_dir: Path) -> dict[str, dict[str, Any]]:
    """Load full `<symbol>` XML definitions from `asset_catalog_ref` (or inline `asset_catalog` fallback)."""
    inline_cat = plan.get("asset_catalog") if isinstance(plan.get("asset_catalog"), dict) else {}
    ref_name = plan.get("asset_catalog_ref")
    full_cat: dict[str, dict[str, Any]] = {}
    if isinstance(ref_name, str) and ref_name.strip():
        rp = Path(ref_name) if Path(ref_name).is_absolute() else (plan_dir / ref_name)
        if rp.is_file():
            loaded = json.loads(rp.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                full_cat = loaded
    for aid, entry in inline_cat.items():
        if isinstance(entry, dict):
            if aid in full_cat and not entry.get("svg_symbol_xml"):
                merged = copy.deepcopy(full_cat[aid])
                merged.update({k: v for k, v in entry.items() if k != "svg_symbol_xml"})
                full_cat[aid] = merged
            elif entry.get("svg_symbol_xml"):
                full_cat[aid] = copy.deepcopy(entry)
    return full_cat


def discover_and_extract(
    case_path: Path | None,
    work_dir: Path,
    output_dir: Path,
    extra_input_dir: Path | None = None,
    publish_configs_to_output: bool = True,
    reset: bool = False,
) -> dict[str, Any]:
    """Role-aware discovery with continuation manifest deduplication, 3-pass replacement, and frozen source evidence."""
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Preserve reviewed edits if `inspect` is re-run without `--reset`
    existing_plan_path = work_dir / "series_plan.json"
    if not reset and existing_plan_path.is_file():
        try:
            prev_plan = json.loads(existing_plan_path.read_text(encoding="utf-8"))
            if isinstance(prev_plan, dict) and prev_plan.get("plan_reviewed") is True:
                prev_rep_path = work_dir / "discovery_report.json"
                prev_rep = json.loads(prev_rep_path.read_text(encoding="utf-8")) if prev_rep_path.is_file() else {}
                prev_rep["preserved_reviewed_plan"] = True
                return {
                    "style_config": prev_plan.get("style_config", {}),
                    "asset_stage_mapping": json.loads((work_dir / "asset_stage_mapping.json").read_text(encoding="utf-8")) if (work_dir / "asset_stage_mapping.json").is_file() else {},
                    "series_plan": prev_plan,
                    "image_gen_plan": json.loads((work_dir / "image_gen_plan.json").read_text(encoding="utf-8")) if (work_dir / "image_gen_plan.json").is_file() else {},
                    "discovery_report": prev_rep,
                }
        except Exception:
            pass

    case_data: dict[str, Any] = {}
    if case_path and case_path.is_file():
        loaded = json.loads(case_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            case_data = loaded

    primary_input_dirs: list[Path] = []
    if extra_input_dir and extra_input_dir.is_dir():
        primary_input_dirs.append(extra_input_dir)
    if case_path and case_path.is_file() and case_path.parent not in primary_input_dirs:
        primary_input_dirs.append(case_path.parent)
    if not primary_input_dirs and Path("/input").is_dir():
        primary_input_dirs.append(Path("/input"))

    base_dirs = list(primary_input_dirs)
    for d in (Path("/input"), Path.cwd()):
        if d.is_dir() and d not in base_dirs:
            base_dirs.append(d)

    task_md = ""
    for b in base_dirs:
        tm = b / "task.md"
        if tm.is_file():
            task_md = tm.read_text(encoding="utf-8", errors="replace")
            break

    res_manifest = load_resources_manifest(base_dirs)
    res_paths = res_manifest.get("resolved_paths", {})
    diagnostics: list[str] = []
    plan_issues: list[dict[str, Any]] = []

    # 1. Locate pre-existing reusable style/mapping configs & track declaring directories!
    existing_style_cfg: dict[str, Any] | None = None
    existing_asset_map: dict[str, Any] | None = None
    style_declaring_dir: Path | None = None
    mapping_declaring_dir: Path | None = None

    for k in ("existing_asset_mapping", "asset_mapping_path", "asset_stage_mapping_path"):
        if case_data.get(k):
            p = _resolve_input_path(case_data[k], base_dirs, res_paths)
            if p and p.is_file():
                existing_asset_map = _load_structured_config_file(p)
                mapping_declaring_dir = p.parent
                if p.parent not in base_dirs:
                    base_dirs.insert(0, p.parent)

    for k in ("existing_style_config", "reusable_style_config", "style_config_path"):
        if case_data.get(k):
            p = _resolve_input_path(case_data[k], base_dirs, res_paths)
            if p and p.is_file():
                existing_style_cfg = _load_structured_config_file(p)
                style_declaring_dir = p.parent
                if p.parent not in base_dirs:
                    base_dirs.insert(0, p.parent)

    # Scan input & nested config subdirectories if not explicitly declared
    for b in primary_input_dirs:
        scan_cfg_files = list(sorted(b.glob("*")))
        for cfg_sub in ("config", "configs", "prior", "series_config", "metadata"):
            if (b / cfg_sub).is_dir():
                scan_cfg_files.extend(sorted((b / cfg_sub).rglob("*")))
        for f in scan_cfg_files:
            if not f.is_file() or f.name == "case.json" or f.suffix.lower() not in {".json", ".yaml", ".yml"}:
                continue
            nl = f.name.lower()
            if existing_asset_map is None and ("asset" in nl or "mapping" in nl or "manifest" in nl):
                loaded_m = _load_structured_config_file(f)
                if "stage_mappings" in loaded_m or "asset_catalog" in loaded_m:
                    existing_asset_map = loaded_m
                    mapping_declaring_dir = f.parent
            elif existing_style_cfg is None and "style" in nl:
                loaded_s = _load_structured_config_file(f)
                if "palette" in loaded_s or "typography" in loaded_s:
                    existing_style_cfg = loaded_s
                    style_declaring_dir = f.parent

    # Follow `reuse_protocol.style_config_ref` relative to `mapping_declaring_dir` if `existing_style_cfg` is still None!
    if existing_style_cfg is None and isinstance(existing_asset_map, dict):
        s_ref = (existing_asset_map.get("reuse_protocol") or {}).get("style_config_ref") or existing_asset_map.get("style_config_ref")
        if isinstance(s_ref, str) and s_ref.strip():
            search_s = ([mapping_declaring_dir] if mapping_declaring_dir else []) + base_dirs
            sp = _resolve_input_path(s_ref, search_s, res_paths)
            if sp and sp.is_file():
                existing_style_cfg = _load_structured_config_file(sp)
                style_declaring_dir = sp.parent

    # 2. Classify reference figures vs asset files vs existing target panels
    ASSET_DIR_NAMES = {"assets", "icons", "materials", "symbols", "elements", "library"}
    REF_DIR_NAMES = {"ref", "refs", "reference", "references", "style_ref", "template", "templates"}
    FIGURE_DIR_NAMES = {"figures", "panels", "stages", "series", "input_figures", "existing_figures"}
    FIG_EXTS = {".svg", ".png", ".jpg", ".jpeg", ".webp"}

    ref_files: list[Path] = []
    ref_resolved: set[str] = set()

    def _add_ref(p: Path | None) -> None:
        if p and p.is_file():
            rp = str(p.resolve())
            if rp not in ref_resolved:
                ref_resolved.add(rp)
                ref_files.append(p)

    for k in ("reference_figure", "reference_figures", "reference_svg", "reference_image", "style_reference", "reference_path"):
        val = case_data.get(k)
        if isinstance(val, str):
            _add_ref(_resolve_input_path(val, base_dirs, res_paths))
        elif isinstance(val, list):
            for item in val:
                if isinstance(item, str):
                    _add_ref(_resolve_input_path(item, base_dirs, res_paths))
                elif isinstance(item, dict) and (item.get("path") or item.get("file")):
                    _add_ref(_resolve_input_path(item.get("path") or item.get("file"), base_dirs, res_paths))

    for rec in res_manifest.get("records", []):
        if isinstance(rec, dict) and rec.get("role") in {"reference", "style_reference"} and rec.get("path"):
            _add_ref(Path(rec["path"]))

    if not ref_files:
        for b in primary_input_dirs:
            for sub in REF_DIR_NAMES:
                rdir = b / sub
                if rdir.is_dir():
                    for f in sorted(rdir.rglob("*")):
                        if f.is_file() and f.suffix.lower() in FIG_EXTS:
                            _add_ref(f)
            for f in sorted(b.glob("*")):
                if f.is_file() and f.suffix.lower() in FIG_EXTS:
                    sl = f.stem.lower()
                    if sl in {"ref", "reference", "style", "template"} or sl.startswith(("ref_", "ref-", "reference_", "style_ref", "template_")):
                        _add_ref(f)

    asset_resolved: set[str] = set()
    for b in primary_input_dirs:
        for sub in ASSET_DIR_NAMES:
            adir = b / sub
            if adir.is_dir():
                for f in adir.rglob("*"):
                    if f.is_file():
                        asset_resolved.add(str(f.resolve()))
    raw_assets_decl = case_data.get("assets") or case_data.get("asset_library") or case_data.get("available_assets") or case_data.get("materials")
    if isinstance(raw_assets_decl, list):
        for it in raw_assets_decl:
            p_raw = it.get("path") or it.get("file") or it.get("svg") or it.get("icon") or it.get("src") if isinstance(it, dict) else (it if isinstance(it, str) else None)
            rp = _resolve_input_path(p_raw, base_dirs, res_paths) if p_raw else None
            if rp and rp.is_file():
                asset_resolved.add(str(rp.resolve()))
    elif isinstance(raw_assets_decl, dict):
        for v in raw_assets_decl.values():
            p_raw = v.get("path") or v.get("file") or v.get("svg") or v.get("icon") or v.get("src") if isinstance(v, dict) else (v if isinstance(v, str) else None)
            rp = _resolve_input_path(p_raw, base_dirs, res_paths) if p_raw else None
            if rp and rp.is_file():
                asset_resolved.add(str(rp.resolve()))

    style_cfg = build_style_config(case_data, task_md, base_dirs, res_manifest, ref_files, existing_style_cfg)
    if (
        isinstance(existing_asset_map, dict)
        and existing_asset_map.get("series_layout_orientation") in {"horizontal", "vertical", "grid"}
        and style_cfg.get("token_sources", {}).get("layout_rules.default_orientation") == "default"
    ):
        style_cfg["layout_rules"]["default_orientation"] = existing_asset_map["series_layout_orientation"]
        style_cfg["token_sources"]["layout_rules.default_orientation"] = "existing_asset_mapping"

    ref_svgs = [f for f in ref_files if f.suffix.lower() == ".svg"]
    asset_catalog = build_asset_catalog(
        case_data, style_cfg, base_dirs, res_manifest, ref_svgs, existing_asset_map, mapping_declaring_dir=mapping_declaring_dir
    )
    scoped_bindings = extract_scoped_inherited_bindings(existing_asset_map)
    inherited_bindings = scoped_bindings["series_defaults"]
    stage_override_bindings = scoped_bindings["stage_overrides"]
    node_override_bindings = scoped_bindings["node_overrides"]

    # 3. Discover on-disk candidate panels & deduplicate paired `.svg` + `.png` exports!
    raw_disk_files: list[Path] = []
    disk_seen: set[str] = set()
    for b in primary_input_dirs:
        candidates: list[Path] = []
        for sub in FIGURE_DIR_NAMES:
            fdir = b / sub
            if fdir.is_dir():
                candidates.extend(sorted(fdir.rglob("*")))
        candidates.extend(sorted(b.glob("*")))
        for cand in candidates:
            if not cand.is_file() or cand.suffix.lower() not in FIG_EXTS:
                continue
            rc = str(cand.resolve())
            if rc in ref_resolved or rc in asset_resolved or rc in disk_seen:
                continue
            lower_parts = {p.lower() for p in cand.relative_to(b).parts[:-1]}
            if lower_parts & (ASSET_DIR_NAMES | REF_DIR_NAMES | {"environment", "work", "output", "config", "configs"}):
                continue
            disk_seen.add(rc)
            raw_disk_files.append(cand)

    # Pair same-directory same-stem `.svg` + `.png` so prior preview exports NEVER become duplicate stages!
    svg_by_dir_stem: dict[tuple[str, str], Path] = {
        (str(f.parent.resolve()), f.stem.lower()): f for f in raw_disk_files if f.suffix.lower() == ".svg"
    }
    paired_preview_rasters: set[str] = set()
    disk_figure_files: list[Path] = []
    for f in raw_disk_files:
        if f.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
            if (str(f.parent.resolve()), f.stem.lower()) in svg_by_dir_stem:
                paired_preview_rasters.add(str(f.resolve()))
                continue
        disk_figure_files.append(f)

    def _entry_list_from_raw(raw_block: Any) -> list[dict[str, Any]]:
        out_list: list[dict[str, Any]] = []
        if isinstance(raw_block, list):
            for it in raw_block:
                if isinstance(it, dict):
                    out_list.append(copy.deepcopy(it))
                elif isinstance(it, str):
                    out_list.append({"path": it, "figure_id": Path(it).stem})
        elif isinstance(raw_block, dict):
            for k, v in raw_block.items():
                if isinstance(v, dict):
                    d = copy.deepcopy(v)
                    d.setdefault("figure_id", str(k))
                    out_list.append(d)
                elif isinstance(v, str):
                    out_list.append({"figure_id": str(k), "path": v})
        return out_list

    def _normalize_fig_entry(
        entry: dict[str, Any],
        idx: int,
        default_operation: str = "auto",
        search_dirs_override: list[Path] | None = None,
    ) -> dict[str, Any]:
        fid = str(entry.get("figure_id") or entry.get("stage_id") or entry.get("id") or entry.get("name") or f"figure_{idx:02d}")
        s_dirs = search_dirs_override or base_dirs
        st_bind = stage_override_bindings.get(fid, {})

        # Separate `old_source` (outgoing panel in a replace op) from `replacement_source` / `source` (incoming artwork!)
        old_src_raw = entry.get("old_source") or entry.get("replaces_svg") or entry.get("replaces_path")
        incoming_src_raw = (
            entry.get("replacement_source")
            or entry.get("replacement_svg")
            or entry.get("replacement_image")
            or entry.get("source_svg")
            or entry.get("input_svg")
            or entry.get("source_raster")
            or entry.get("source_image")
            or entry.get("source_path")
            or entry.get("path")
            or entry.get("file")
            or entry.get("svg")
            or entry.get("image")
        )
        old_src_path = _resolve_input_path(old_src_raw, s_dirs, res_paths) if old_src_raw else None
        src_path = _resolve_input_path(incoming_src_raw, s_dirs, res_paths) if incoming_src_raw else None
        src_ext = src_path.suffix.lower() if (src_path and src_path.is_file()) else ""
        has_explicit_nodes = bool(entry.get("nodes"))

        raw_op = str(entry.get("operation") or entry.get("action") or entry.get("mode") or default_operation).lower()
        replaces_target = str(
            entry.get("replaces")
            or entry.get("replaces_target")
            or entry.get("replace_target")
            or entry.get("target_figure")
            or entry.get("target_id")
            or ""
        ).strip()

        if raw_op in {"replace", "rebuild", "overwrite", "replace_figure", "update", "modify"} or bool(replaces_target):
            operation = "replace"
        elif raw_op in {"add", "new", "create", "synthesize", "synthesize_new"}:
            operation = "add"
        else:
            operation = "keep" if (src_path and src_path.is_file() and not has_explicit_nodes) else "add"

        # Determine render/build `action` cleanly WITHOUT collapsing incoming complete `.svg` artwork to a 1-node placeholder!
        explicit_render = str(entry.get("render_mode") or "").lower()
        if explicit_render in {"pure_png", "hybrid_image_edit"}:
            action = explicit_render
        elif operation == "replace":
            # Note: in legacy `action: "replace_figure", source_svg: "fig2.svg", nodes: [...]`, `source_svg` is the outgoing panel when `nodes` are given!
            if has_explicit_nodes:
                if old_src_path is None and src_path is not None and src_ext == ".svg" and not entry.get("replacement_source") and not entry.get("replacement_svg"):
                    old_src_path = src_path
                    src_path = None
                    src_ext = ""
                action = "replace_figure"
            elif src_path and src_path.is_file():
                action = "unify_existing" if src_ext == ".svg" else "unify_raster"
            else:
                action = "replace_figure"
        elif operation == "add":
            if not has_explicit_nodes and src_path and src_path.is_file():
                action = "unify_existing" if src_ext == ".svg" else "unify_raster"
            else:
                action = "synthesize_new"
        else:
            if src_path and src_path.is_file():
                action = "unify_existing" if src_ext == ".svg" else "unify_raster"
            else:
                if incoming_src_raw and not has_explicit_nodes:
                    diagnostics.append(f"Figure '{fid}' declared source '{incoming_src_raw}' which was not found on disk.")
                action = "synthesize_new"

        explicit_out_svg = entry.get("output_svg") or entry.get("target_svg")
        explicit_out_png = entry.get("output_png") or entry.get("preview_png") or entry.get("target_png")
        out_svg_name = str(explicit_out_svg or f"figures/{slugify_id(fid)}.svg").replace("\\", "/")
        out_png_name = str(explicit_out_png or str(Path(out_svg_name).with_suffix(".png"))).replace("\\", "/")

        # Parse required assets honoring `required_count == 0` prohibitions and `strict_explicit=True`!
        req_assets: list[dict[str, Any]] = []
        raw_objs = entry.get("required_assets") if "required_assets" in entry else (
            entry.get("assets") if "assets" in entry else (entry.get("objects") or entry.get("asset_mapping") or [])
        )
        if isinstance(raw_objs, dict):
            for ok, ov in raw_objs.items():
                if isinstance(ov, int):
                    aid = resolve_asset_for_object(ok, None, asset_catalog, inherited_bindings, diagnostics, stage_bindings=st_bind)
                    req_assets.append({"object_type": ok, "asset_id": aid, "required_count": int(ov)})
                elif isinstance(ov, dict):
                    exp_aid = ov.get("asset_id") or ov.get("asset")
                    aid = resolve_asset_for_object(
                        str(ov.get("object_type") or ok),
                        str(exp_aid) if exp_aid else None,
                        asset_catalog,
                        inherited_bindings,
                        diagnostics,
                        stage_bindings=st_bind,
                        strict_explicit=bool(exp_aid),
                    )
                    req_assets.append(
                        {
                            "object_type": str(ov.get("object_type") or ok),
                            "asset_id": aid,
                            "required_count": int(ov.get("count", ov.get("required_count", 1))),
                            "node_id": ov.get("node_id"),
                            "scientific_meaning": str(ov.get("scientific_meaning") or ov.get("meaning") or ""),
                            "scope": str(ov.get("scope") or ("stage_override" if ok.lower() in st_bind else "series")),
                        }
                    )
                elif isinstance(ov, str):
                    aid = resolve_asset_for_object(ok, ov, asset_catalog, inherited_bindings, diagnostics, stage_bindings=st_bind, strict_explicit=True)
                    req_assets.append({"object_type": ok, "asset_id": aid, "required_count": 1})
        elif isinstance(raw_objs, list):
            for oitem in raw_objs:
                if isinstance(oitem, dict):
                    otype = str(oitem.get("object_type") or oitem.get("type") or oitem.get("role") or oitem.get("name") or oitem.get("asset_id") or "object")
                    exp_aid = oitem.get("asset_id") or oitem.get("asset")
                    aid = resolve_asset_for_object(
                        otype,
                        str(exp_aid) if exp_aid else None,
                        asset_catalog,
                        inherited_bindings,
                        diagnostics,
                        stage_bindings=st_bind,
                        strict_explicit=bool(exp_aid),
                    )
                    req_assets.append(
                        {
                            "object_type": otype,
                            "asset_id": aid,
                            "required_count": int(oitem.get("count", oitem.get("required_count", 1))),
                            "scientific_meaning": str(oitem.get("scientific_meaning") or oitem.get("meaning") or ""),
                            "node_id": oitem.get("node_id"),
                            "scope": str(oitem.get("scope") or "series"),
                        }
                    )
                elif isinstance(oitem, str):
                    aid = resolve_asset_for_object(oitem, None, asset_catalog, inherited_bindings, diagnostics, stage_bindings=st_bind)
                    req_assets.append({"object_type": oitem, "asset_id": aid, "required_count": 1})

        nodes: list[dict[str, Any]] = []
        for nidx, nd in enumerate(entry.get("nodes") or [], start=1):
            if isinstance(nd, dict):
                nid = str(nd.get("id") or nd.get("node_id") or f"n{nidx}")
                ntype = str(nd.get("object_type") or nd.get("type") or nd.get("role") or nd.get("asset_id") or "module")
                exp_aid = nd.get("asset_id") or nd.get("asset") or node_override_bindings.get(f"{fid}::{nid}")
                has_explicit_cnt = ("asset_count" in nd) or ("count" in nd)
                naid = resolve_asset_for_object(
                    ntype,
                    str(exp_aid) if exp_aid else None,
                    asset_catalog,
                    inherited_bindings,
                    diagnostics,
                    stage_bindings=st_bind,
                    strict_explicit=bool(nd.get("asset_id") or nd.get("asset")),
                )
                nodes.append(
                    {
                        "id": nid,
                        "label": str(nd.get("label") or nd.get("text") or nd.get("title") or f"Node {nidx}"),
                        "sublabel": str(nd.get("sublabel") or nd.get("detail") or nd.get("formula") or ""),
                        "object_type": ntype,
                        "role": str(nd.get("role") or ntype),
                        "asset_id": naid,
                        "asset_count": int(nd.get("asset_count", nd.get("count", 1))),
                        "explicit_count": has_explicit_cnt,
                    }
                )
            elif isinstance(nd, str):
                naid = resolve_asset_for_object(nd, None, asset_catalog, inherited_bindings, diagnostics, stage_bindings=st_bind)
                nodes.append(
                    {
                        "id": f"n{nidx}",
                        "label": nd,
                        "sublabel": "",
                        "object_type": "module",
                        "role": "module",
                        "asset_id": naid,
                        "asset_count": 1,
                        "explicit_count": False,
                    }
                )

        edges: list[dict[str, Any]] = []
        explicit_edges_supplied = any(k in entry for k in ("edges", "connections", "arrows"))
        raw_edges = entry.get("edges") if "edges" in entry else (entry.get("connections") if "connections" in entry else (entry.get("arrows") or []))
        for eitem in (raw_edges or []):
            if isinstance(eitem, dict) and (eitem.get("from") or eitem.get("source")) and (eitem.get("to") or eitem.get("target")):
                edges.append(
                    {
                        "from": str(eitem.get("from") or eitem.get("source")),
                        "to": str(eitem.get("to") or eitem.get("target")),
                        "label": str(eitem.get("label") or eitem.get("text") or ""),
                        "style": str(eitem.get("style") or ("dashed" if eitem.get("dashed") else "solid")),
                        "bidirectional": bool(eitem.get("bidirectional", False)),
                    }
                )
            elif isinstance(eitem, (list, tuple)) and len(eitem) >= 2:
                edges.append(
                    {
                        "from": str(eitem[0]),
                        "to": str(eitem[1]),
                        "label": str(eitem[2]) if len(eitem) >= 3 else "",
                        "style": "solid",
                        "bidirectional": False,
                    }
                )

        auto_chain_flag = entry.get("auto_chain")
        if nodes and not explicit_edges_supplied and len(nodes) >= 2:
            if auto_chain_flag is True:
                for i in range(len(nodes) - 1):
                    edges.append({"from": nodes[i]["id"], "to": nodes[i + 1]["id"], "label": "", "style": "solid", "bidirectional": False})
            elif auto_chain_flag is None:
                # Chain sequentially for structured case input while marking `edges_inferred_auto_chain: True` for `validate-plan` review
                for i in range(len(nodes) - 1):
                    edges.append({"from": nodes[i]["id"], "to": nodes[i + 1]["id"], "label": "", "style": "solid", "bidirectional": False})

        if nodes and not req_assets:
            agg: Counter[tuple[str, str]] = Counter()
            for nd in nodes:
                cnt_v = int(nd.get("asset_count", 1))
                if cnt_v > 0:
                    agg[(nd["object_type"], nd["asset_id"])] += cnt_v
            for (otype, aid), cnt in agg.items():
                req_assets.append({"object_type": otype, "asset_id": aid, "required_count": cnt})

        ori_raw = entry.get("layout_orientation") or entry.get("orientation")
        ori: str | None = None
        if isinstance(ori_raw, str) and ori_raw.strip():
            ol = ori_raw.strip().lower()
            ori = "vertical" if ol in {"vertical", "tb", "column"} else ("grid" if ol in {"grid", "2d", "matrix"} else "horizontal")

        preserve_labels = [str(x) for x in (entry.get("preserve_labels") or entry.get("required_labels") or entry.get("preserved_labels") or []) if x]
        for nd in nodes:
            if nd["label"] and nd["label"] not in preserve_labels:
                preserve_labels.append(nd["label"])
            if nd["sublabel"] and nd["sublabel"] not in preserve_labels:
                preserve_labels.append(nd["sublabel"])

        # Keep unknown node counts as `None` (never inventing `0` or `1` for raster or unparsed panels!)
        exp_nc = entry.get("expected_node_count") if entry.get("expected_node_count") is not None else entry.get("node_count")
        if exp_nc is None and nodes:
            exp_nc = len(nodes)
        if action == "unify_raster" and entry.get("expected_node_count") is None:
            exp_nc = None

        return {
            "figure_id": fid,
            "rename_figure_id": entry.get("rename_figure_id") or entry.get("new_figure_id"),
            "title": str(entry.get("title") or entry.get("caption") or ""),
            "operation": operation,
            "action": action,
            "replaces_target": replaces_target or None,
            "old_source": str(old_src_path) if old_src_path else None,
            "replacement_source": str(src_path) if (operation == "replace" and src_path) else None,
            "source_svg": str(src_path) if (src_path and src_ext == ".svg") else None,
            "source_raster": str(src_path) if (src_path and src_ext in {".png", ".jpg", ".jpeg", ".webp"}) else None,
            "replaces_svg": str(old_src_path) if (old_src_path and old_src_path.suffix.lower() == ".svg") else None,
            "output_svg": out_svg_name,
            "output_png": out_png_name,
            "_explicit_output_svg": explicit_out_svg is not None,
            "_explicit_output_png": explicit_out_png is not None,
            "_explicit_edges": explicit_edges_supplied or (auto_chain_flag is True),
            "auto_chain": bool(auto_chain_flag) if auto_chain_flag is not None else False,
            "render_png": bool(entry.get("render_png", case_data.get("render_png", True))),
            "preview_dpi": entry.get("preview_dpi") or entry.get("png_dpi") or case_data.get("preview_dpi") or case_data.get("png_dpi") or 300,
            "require_image_gen": bool(entry.get("require_image_gen", False)),
            "allow_legend_tray": bool(entry.get("allow_legend_tray", False)),
            "use_image_gen": bool(entry.get("use_image_gen") or entry.get("require_image_gen")
                or (action in {"unify_raster","hybrid_image_edit","pure_png"} and (case_data.get("require_image_gen") or case_data.get("require_image_generation")))),
            "render_mode": str(entry["render_mode"]).lower() if entry.get("render_mode") else None,
            "grid_cols": int(entry["grid_cols"]) if entry.get("grid_cols") is not None else None,
            "protected_regions": copy.deepcopy(list(entry.get("protected_regions") or [])),
            "empty_guard_zones": copy.deepcopy(list(entry.get("empty_guard_zones") or [])),
            "text_free_zones": copy.deepcopy(list(entry.get("text_free_zones") or [])),
            "placement_slots": copy.deepcopy(list(entry.get("placement_slots") or [])),
            "overlay_labels": copy.deepcopy(list(entry.get("overlay_labels") or [])),
            "layout_orientation": ori,
            "expected_node_count": int(exp_nc) if exp_nc is not None else None,
            "required_assets": req_assets,
            "preserve_labels": preserve_labels,
            "object_Replacements": entry.get("object_replacements") or entry.get("label_asset_map") or {},
            "stage_object_bindings": dict(st_bind),
            "nodes": nodes,
            "edges": edges,
        }

    # 4. Reconcile Continuation Stage Manifest + Disk Panels + Base/Primary/Delta Operations!
    base_raw_list: list[dict[str, Any]] = []
    for bk in ("existing_figures", "input_figures", "base_figures"):
        if case_data.get(bk):
            base_raw_list.extend(_entry_list_from_raw(case_data.get(bk)))

    primary_raw_list: list[dict[str, Any]] = []
    for pk in ("figures", "series", "stages", "panels"):
        if case_data.get(pk):
            primary_raw_list = _entry_list_from_raw(case_data.get(pk))
            break

    delta_ops: list[tuple[str, dict[str, Any]]] = []
    for add_k in ("new_figures", "add_figures", "added_figures"):
        for it in _entry_list_from_raw(case_data.get(add_k)):
            delta_ops.append(("add", it))
    for rep_k in ("replace_figures", "replaced_figures", "updated_figures"):
        for it in _entry_list_from_raw(case_data.get(rep_k)):
            delta_ops.append(("replace", it))

    primary_is_delta_only = bool(primary_raw_list) and all(
        str(it.get("operation") or it.get("action") or it.get("mode") or "").lower()
        in {"add", "new", "create", "synthesize", "synthesize_new", "replace", "rebuild", "overwrite", "replace_figure", "update", "modify"}
        or bool(it.get("replaces") or it.get("replace_target") or it.get("target_figure") or it.get("target_id"))
        for it in primary_raw_list
    )

    figures_plan: list[dict[str, Any]] = []
    claimed_disk_paths: set[str] = set()

    def _register_claimed_source(fp: dict[str, Any]) -> None:
        for sk in ("source_svg", "source_raster", "old_source", "replacement_source", "replaces_svg"):
            if fp.get(sk):
                try:
                    rp = Path(fp[sk]).resolve()
                    claimed_disk_paths.add(str(rp))
                    # Also mark any paired same-stem `.png` preview as claimed so it isn't flagged unassigned!
                    paired_png = rp.with_suffix(".png")
                    if paired_png.exists():
                        claimed_disk_paths.add(str(paired_png.resolve()))
                except Exception:
                    pass

    if base_raw_list:
        for it in base_raw_list:
            fp = _normalize_fig_entry(it, len(figures_plan) + 1, default_operation="keep")
            figures_plan.append(fp)
            _register_claimed_source(fp)

    # Seed from versioned continuation `stage_mappings` first (resolving strictly inside current case's input tree!)
    prior_search_dirs = ([mapping_declaring_dir] if mapping_declaring_dir else []) + base_dirs
    allowed_cont_roots = [d.resolve() for d in (([mapping_declaring_dir] if mapping_declaring_dir else []) + primary_input_dirs) if d and d.exists()]

    def _within_current_input_tree(cand_p: Path) -> bool:
        rp = cand_p.resolve()
        return any(rp == ar or ar in rp.parents for ar in allowed_cont_roots)

    if not figures_plan and (not primary_raw_list or primary_is_delta_only):
        if isinstance(existing_asset_map, dict) and isinstance(existing_asset_map.get("stage_mappings"), list):
            for sm in existing_asset_map["stage_mappings"]:
                if not isinstance(sm, dict) or not sm.get("figure_id"):
                    continue
                resolved_stage_file: Path | None = None
                for cand_k in ("output_svg", "source_svg", "output_png", "source_raster"):
                    if sm.get(cand_k):
                        cand_p = _resolve_input_path(sm[cand_k], prior_search_dirs, res_paths)
                        if cand_p and cand_p.is_file() and _within_current_input_tree(cand_p):
                            resolved_stage_file = cand_p
                            break
                # Only seed prior stages that actually exist as carried-forward files in THIS case's input tree!
                if resolved_stage_file is None:
                    continue
                if sm.get("output_png"):
                    pp = _resolve_input_path(sm["output_png"], prior_search_dirs, res_paths)
                    if pp and pp.is_file():
                        claimed_disk_paths.add(str(pp.resolve()))
                seed_entry: dict[str, Any] = {
                    "figure_id": sm["figure_id"],
                    "operation": "keep",
                    "path": str(resolved_stage_file),
                    "output_svg": sm.get("output_svg") or f"figures/{slugify_id(sm['figure_id'])}.svg",
                    "output_png": sm.get("output_png") or f"figures/{slugify_id(sm['figure_id'])}.png",
                    "layout_orientation": sm.get("layout_orientation"),
                    "required_assets": sm.get("required_assets") or [],
                    "preserved_labels": sm.get("preserved_labels") or sm.get("preserve_labels") or [],
                }
                if sm.get("node_count") is not None and resolved_stage_file.suffix.lower() == ".svg":
                    seed_entry["expected_node_count"] = sm["node_count"]
                fp = _normalize_fig_entry(seed_entry, len(figures_plan) + 1, default_operation="keep", search_dirs_override=prior_search_dirs)
                fp["_prior_output_svg"] = sm.get("output_svg")
                fp["_prior_output_png"] = sm.get("output_png")
                figures_plan.append(fp)
                _register_claimed_source(fp)

        # Also seed any remaining on-disk existing panels not yet covered by `stage_mappings`
        if disk_figure_files:
            # Pre-collect paths referenced by incoming delta/primary operations so a new replacement artwork file on disk isn't seeded twice!
            incoming_op_paths: set[str] = set()
            for raw_op_it in (primary_raw_list if primary_is_delta_only else []) + [x[1] for x in delta_ops]:
                op_kind = str(raw_op_it.get("operation") or raw_op_it.get("action") or "").lower()
                is_add_or_rep = op_kind in {"add", "new", "create", "synthesize", "synthesize_new", "replace", "replace_figure", "update"} or bool(
                    raw_op_it.get("replaces") or raw_op_it.get("replace_target")
                )
                if is_add_or_rep:
                    for rk in ("replacement_source", "replacement_svg", "replacement_image", "path", "file", "source_svg", "source_raster"):
                        if raw_op_it.get(rk) and not (rk == "source_svg" and raw_op_it.get("nodes")):
                            rp_op = _resolve_input_path(raw_op_it[rk], base_dirs, res_paths)
                            if rp_op and rp_op.is_file():
                                # Only exclude from base disk seeding if it is an `add` source OR an explicit `replacement_source` with a different target!
                                if op_kind in {"add", "new", "create", "synthesize", "synthesize_new"} or rk.startswith("replacement_") or raw_op_it.get("replaces"):
                                    incoming_op_paths.add(str(rp_op.resolve()))

            for df in disk_figure_files:
                rdf = str(df.resolve())
                if rdf in claimed_disk_paths or rdf in incoming_op_paths:
                    continue
                seed_entry = {"figure_id": df.stem, "operation": "keep", "path": str(df)}
                fp = _normalize_fig_entry(seed_entry, len(figures_plan) + 1, default_operation="keep")
                figures_plan.append(fp)
                _register_claimed_source(fp)

    def _resolve_replacement_target_idx(op_fp: dict[str, Any], op_ptr: str) -> int | None:
        """3-Pass strict target resolution:
        Pass 1: Exact stable `replaces_target` ID (or `op_fp.figure_id` when `replaces_target` omitted).
        Pass 2: Exact resolved `old_source` / prior mapped output path.
        Pass 3: Unique stem fallback (rejects ambiguous >=2 stem matches instead of guessing first!).
        """
        explicit_tid = op_fp.get("replaces_target")
        # Pass 1a: Exact `replaces_target` against `existing.figure_id`
        if explicit_tid:
            tid_low = explicit_tid.strip().lower()
            exact_id_hits = [i for i, ex in enumerate(figures_plan) if ex["figure_id"].lower() == tid_low]
            if len(exact_id_hits) == 1:
                return exact_id_hits[0]
            slug_hits = [i for i, ex in enumerate(figures_plan) if slugify_id(ex["figure_id"]) == slugify_id(explicit_tid)]
            if len(slug_hits) == 1:
                return slug_hits[0]

        # Pass 2: Exact resolved path match (`old_source`, `replaces_svg`, or prior mapped path)
        cand_paths: set[str] = set()
        for pk in ("old_source", "replaces_svg"):
            if op_fp.get(pk) and Path(op_fp[pk]).exists():
                cand_paths.add(str(Path(op_fp[pk]).resolve()))
        if explicit_tid:
            rp_tid = _resolve_input_path(explicit_tid, prior_search_dirs, res_paths)
            if rp_tid and rp_tid.is_file():
                cand_paths.add(str(rp_tid.resolve()))
        if cand_paths:
            path_hits: list[int] = []
            for i, ex in enumerate(figures_plan):
                ex_paths = {
                    str(Path(ex[k]).resolve())
                    for k in ("source_svg", "source_raster", "old_source")
                    if ex.get(k) and Path(ex[k]).exists()
                }
                for pk_rel in ("_prior_output_svg", "_prior_output_png", "output_svg", "output_png"):
                    if ex.get(pk_rel):
                        rp_ex = _resolve_input_path(ex[pk_rel], prior_search_dirs, res_paths)
                        if rp_ex and rp_ex.is_file():
                            ex_paths.add(str(rp_ex.resolve()))
                if cand_paths & ex_paths:
                    path_hits.append(i)
            if len(path_hits) == 1:
                return path_hits[0]

        # Pass 1b: If `replaces_target` was NOT set, check exact `op_fp["figure_id"]` == `existing["figure_id"]`
        if not explicit_tid:
            fid_low = op_fp["figure_id"].lower()
            fid_hits = [i for i, ex in enumerate(figures_plan) if ex["figure_id"].lower() == fid_low]
            if len(fid_hits) == 1:
                return fid_hits[0]

        # Pass 3: Unique stem fallback (ONLY when unique across all base figures!)
        probe_stem = Path(explicit_tid).stem.lower() if explicit_tid else (
            Path(op_fp["old_source"]).stem.lower() if op_fp.get("old_source") else op_fp["figure_id"].lower()
        )
        stem_hits: list[int] = []
        for i, ex in enumerate(figures_plan):
            stems = {
                Path(ex[k]).stem.lower()
                for k in ("source_svg", "source_raster", "output_svg", "output_png")
                if ex.get(k)
            }
            if probe_stem in stems:
                stem_hits.append(i)
        if len(stem_hits) == 1:
            return stem_hits[0]
        if len(stem_hits) > 1:
            msg = f"Ambiguous replacement target '{explicit_tid or probe_stem}' matched multiple stages {[figures_plan[i]['figure_id'] for i in stem_hits]}."
            diagnostics.append(msg)
            plan_issues.append({"pointer": f"{op_ptr}/replaces_target", "code": "ambiguous_replacement_target", "severity": "error", "detail": msg})
            return None

        if op_fp.get("operation") == "replace" and figures_plan:
            msg = f"Replacement target '{explicit_tid or op_fp['figure_id']}' not found among existing stages {[f['figure_id'] for f in figures_plan]}."
            diagnostics.append(msg)
            plan_issues.append({"pointer": f"{op_ptr}/replaces_target", "code": "missing_replacement_target", "severity": "error", "detail": msg})
        return None

    def _apply_inplace_replacement(match_idx: int, op_fp: dict[str, Any]) -> None:
        old_fp = figures_plan[match_idx]
        # Preserve outgoing stable `figure_id` & slot order unless `rename_figure_id` was explicitly requested!
        op_fp["figure_id"] = str(op_fp.get("rename_figure_id") or old_fp["figure_id"])
        op_fp["operation"] = "replace"
        # Track `old_source` separately from incoming `replacement_source` / `source_svg`!
        outgoing_src = old_fp.get("source_svg") or old_fp.get("source_raster")
        if not op_fp.get("old_source") and outgoing_src:
            op_fp["old_source"] = outgoing_src
        if not op_fp.get("replaces_svg") and old_fp.get("source_svg"):
            op_fp["replaces_svg"] = old_fp["source_svg"]
        # Inherit stage orientation from outgoing panel when replacement didn't override orientation
        if not op_fp.get("layout_orientation") and old_fp.get("layout_orientation"):
            op_fp["layout_orientation"] = old_fp["layout_orientation"]
        # Merge `output_svg` and `output_png` INDEPENDENTLY!
        if not op_fp.get("_explicit_output_svg"):
            op_fp["output_svg"] = old_fp["output_svg"]
        if not op_fp.get("_explicit_output_png"):
            if op_fp.get("_explicit_output_svg"):
                op_fp["output_png"] = str(Path(op_fp["output_svg"]).with_suffix(".png")).replace("\\", "/")
            else:
                op_fp["output_png"] = old_fp["output_png"]
        # Carry stage-local bindings unless overridden
        merged_st_bind = dict(old_fp.get("stage_object_bindings") or {})
        merged_st_bind.update(op_fp.get("stage_object_bindings") or {})
        op_fp["stage_object_bindings"] = merged_st_bind
        figures_plan[match_idx] = op_fp

    for p_idx, it in enumerate(primary_raw_list):
        fp = _normalize_fig_entry(it, len(figures_plan) + 1)
        _register_claimed_source(fp)
        if fp["operation"] == "replace" and (primary_is_delta_only or base_raw_list or figures_plan):
            match_idx = _resolve_replacement_target_idx(fp, f"/figures/{p_idx}")
            if match_idx is not None:
                _apply_inplace_replacement(match_idx, fp)
                continue
            elif figures_plan:
                # Keep unresolvable replacement flagged in `plan_issues` without corrupting existing slots
                fp["_unresolved_replacement"] = True
        figures_plan.append(fp)

    for d_idx, (def_op, it) in enumerate(delta_ops):
        fp = _normalize_fig_entry(it, len(figures_plan) + 1, default_operation=def_op)
        _register_claimed_source(fp)
        if fp["operation"] == "replace" or def_op == "replace":
            match_idx = _resolve_replacement_target_idx(fp, f"/replace_figures/{d_idx}")
            if match_idx is not None:
                _apply_inplace_replacement(match_idx, fp)
                continue
            else:
                fp["_unresolved_replacement"] = True
        figures_plan.append(fp)

    # Clean internal helper flags & check stage-level graph/asset issues
    final_fids: set[str] = set()
    for idx, fp in enumerate(figures_plan):
        ptr = f"/figures/{idx}"
        if fp["figure_id"] in final_fids:
            fp["figure_id"] = f"{fp['figure_id']}_{idx + 1:02d}"
        final_fids.add(fp["figure_id"])

        if fp["action"] in {"synthesize_new", "replace_figure"} and not fp.get("nodes"):
            plan_issues.append(
                {
                    "pointer": f"{ptr}/nodes",
                    "code": "missing_stage_topology",
                    "severity": "error",
                    "detail": f"Figure '{fp['figure_id']}' ({fp['action']}) has no `nodes` graph specification and no incoming `.svg` file.",
                }
            )
        if fp.get("nodes") and len(fp["nodes"]) >= 2 and not fp.get("_explicit_edges"):
            plan_issues.append(
                {
                    "pointer": f"{ptr}/edges",
                    "code": "implicit_auto_chain_review",
                    "severity": "warning",
                    "detail": f"Figure '{fp['figure_id']}' has {len(fp['nodes'])} nodes without explicit `edges` or `auto_chain: true`; sequential edges were provisionally proposed.",
                }
            )
        for r_idx, ra in enumerate(fp.get("required_assets", [])):
            if ra["asset_id"] not in asset_catalog:
                plan_issues.append(
                    {
                        "pointer": f"{ptr}/required_assets/{r_idx}/asset_id",
                        "code": "unknown_asset_id",
                        "severity": "error",
                        "detail": f"Requested asset_id '{ra['asset_id']}' does not exist in asset_catalog.",
                    }
                )
        fp.pop("_explicit_output_svg", None)
        fp.pop("_explicit_output_png", None)
        fp.pop("_prior_output_svg", None)
        fp.pop("_prior_output_png", None)

    unassigned_disk_figures = [
        str(df) for df in disk_figure_files if str(df.resolve()) not in claimed_disk_paths
    ]
    if unassigned_disk_figures:
        diagnostics.append(
            f"Found {len(unassigned_disk_figures)} additional figure file(s) in input not referenced by case.json: "
            f"{unassigned_disk_figures}."
        )

    # 5. Freeze Pre-Mutation Source Evidence (`/app/work/frozen_source_evidence.json`)
    frozen_figures: dict[str, Any] = {}
    for fp in figures_plan:
        fid = fp["figure_id"]
        if fp["action"] == "unify_existing" and fp.get("source_svg") and Path(fp["source_svg"]).is_file():
            ev = analyze_svg_structure_for_evidence(Path(fp["source_svg"]))
            if fp.get("expected_node_count") is None:
                fp["expected_node_count"] = ev["node_count"]
            if not fp.get("layout_orientation"):
                fp["layout_orientation"] = ev["detected_orientation"]
            frozen_figures[fid] = {"figure_id": fid, "operation": fp["operation"], "action": fp["action"], **ev}
        elif fp["action"] == "unify_raster" and fp.get("source_raster") and Path(fp["source_raster"]).is_file():
            ev = analyze_raster_for_evidence(Path(fp["source_raster"]))
            frozen_figures[fid] = {"figure_id": fid, "operation": fp["operation"], "action": fp["action"], **ev}
        else:
            # Synthesized / replaced stage: freeze outgoing panel orientation if available, plus planned graph expectations
            out_ori: str | None = None
            old_p = Path(fp["old_source"]) if (fp.get("old_source") and Path(fp["old_source"]).is_file()) else None
            if old_p and old_p.suffix.lower() == ".svg":
                try:
                    old_ev = analyze_svg_structure_for_evidence(old_p)
                    out_ori = old_ev["detected_orientation"]
                except Exception:
                    pass
            frozen_figures[fid] = {
                "figure_id": fid,
                "operation": fp["operation"],
                "action": fp["action"],
                "old_source": fp.get("old_source"),
                "outgoing_detected_orientation": out_ori,
                "node_count": len(fp.get("nodes") or []),
                "directed_edges": copy.deepcopy(fp.get("edges") or []),
                "exact_label_runs": list(fp.get("preserve_labels") or []),
                "label_multiset": dict(Counter(fp.get("preserve_labels") or [])),
                "protected_layers": [],
            }
            if not fp.get("layout_orientation") and out_ori:
                fp["layout_orientation"] = out_ori

    frozen_evidence = {
        "schema_version": "2.0",
        "case_id": case_data.get("case_id", "standalone-series-case"),
        "figures": frozen_figures,
    }
    atomic_write_json(work_dir / "frozen_source_evidence.json", frozen_evidence)

    # Register all object types into style_config semantic_roles
    all_object_types: list[str] = []
    for fp in figures_plan:
        for ra in fp.get("required_assets", []):
            all_object_types.append(ra["object_type"])
        for nd in fp.get("nodes", []):
            all_object_types.append(nd["object_type"])
            all_object_types.append(nd["role"])
    register_object_roles_into_style(style_cfg, all_object_types)

    used_asset_ids: set[str] = set(inherited_bindings.values())
    for st_m in stage_override_bindings.values():
        used_asset_ids.update(st_m.values())
    for fp in figures_plan:
        for ra in fp.get("required_assets", []):
            if ra["asset_id"] in asset_catalog:
                used_asset_ids.add(ra["asset_id"])
        for nd in fp.get("nodes", []):
            if nd["asset_id"] in asset_catalog:
                used_asset_ids.add(nd["asset_id"])
    for aid, entry in asset_catalog.items():
        if entry.get("source_kind") != "builtin_vector":
            used_asset_ids.add(aid)

    export_catalog = {
        aid: copy.deepcopy(entry)
        for aid, entry in asset_catalog.items()
        if aid in used_asset_ids or aid in {"catalyst", "substrate", "intermediate", "product", "module"}
    }

    # Preserve confirmed series-level `object_asset_bindings` WITHOUT clobbering them with stage-local overrides!
    series_object_bindings = dict(inherited_bindings)
    for fp in figures_plan:
        st_ov = fp.get("stage_object_bindings") or {}
        for ra in fp.get("required_assets", []):
            ot_l = str(ra["object_type"]).strip().lower()
            aid_s = str(ra["asset_id"])
            if ra.get("scope") == "stage_override" or ot_l in st_ov:
                st_ov[ot_l] = aid_s
            elif ot_l not in series_object_bindings and aid_s in export_catalog:
                series_object_bindings[ot_l] = aid_s
        for nd in fp.get("nodes", []):
            ot_l = str(nd["object_type"]).strip().lower()
            aid_s = str(nd["asset_id"])
            if ot_l not in series_object_bindings and ot_l not in st_ov and aid_s in export_catalog:
                series_object_bindings[ot_l] = aid_s
        fp["stage_object_bindings"] = st_ov

    inherited_series_id = (
        str(existing_asset_map["series_id"])
        if isinstance(existing_asset_map, dict) and existing_asset_map.get("series_id")
        else None
    )
    series_id = str(case_data.get("series_id") or inherited_series_id or case_data.get("case_id") or "scientific-figure-series")

    asset_stage_mapping = {
        "schema_version": "2.0",
        "series_id": series_id,
        "style_id": style_cfg["style_id"],
        "series_layout_orientation": style_cfg["layout_rules"]["default_orientation"],
        "object_asset_bindings": series_object_bindings,
        "stage_object_bindings": {fp["figure_id"]: fp["stage_object_bindings"] for fp in figures_plan if fp.get("stage_object_bindings")},
        "asset_catalog": export_catalog,
        "stage_mappings": [
            {
                "order": i + 1,
                "figure_id": fp["figure_id"],
                "operation": fp["operation"],
                "action": fp["action"],
                "old_source": fp.get("old_source"),
                "replacement_source": fp.get("replacement_source"),
                "source_svg": fp.get("source_svg"),
                "source_raster": fp.get("source_raster"),
                "output_svg": fp["output_svg"],
                "output_png": fp["output_png"],
                "layout_orientation": fp["layout_orientation"] or style_cfg["layout_rules"]["default_orientation"],
                "expected_node_count": fp["expected_node_count"],
                "required_assets": fp["required_assets"],
                "stage_object_bindings": fp.get("stage_object_bindings", {}),
                "node_bindings": fp.get("nodes", []),
                "preserve_labels": fp["preserve_labels"],
            }
            for i, fp in enumerate(figures_plan)
        ],
        "reuse_protocol": {
            "style_config_ref": "style_config.json",
            "how_to_add_or_replace_stage": (
                "Patch `series_plan.json` via `series_toolkit.py validate-plan --patch ...` keyed by stable `figure_id`, "
                "then run `series_toolkit.py build --strict --case /input/case.json`."
            ),
        },
    }

    # Save full symbol XML catalog separately so `series_plan.json` stays lean & free of base64 bloat!
    atomic_write_json(work_dir / "asset_catalog_full.json", export_catalog)
    compact_summary = _compact_catalog_summary(export_catalog)

    series_plan = {
        "schema_version": "2.0",
        "plan_reviewed": False,
        "case_id": case_data.get("case_id", "standalone-series-case"),
        "series_id": series_id,
        "style_config_output": str(case_data.get("style_config_output") or "style_config.json"),
        "asset_mapping_output": str(case_data.get("asset_mapping_output") or "asset_stage_mapping.json"),
        "style_config_path": str(output_dir / "style_config.json"),
        "asset_stage_mapping_path": str(output_dir / "asset_stage_mapping.json"),
        "asset_catalog_ref": "asset_catalog_full.json",
        "frozen_evidence_ref": "frozen_source_evidence.json",
        "style_config": style_cfg,
        "object_asset_bindings": series_object_bindings,
        "asset_catalog": compact_summary,
        "global_label_to_asset_rules": case_data.get("object_asset_map") or case_data.get("asset_rules") or {},
        "figures": figures_plan,
        "require_image_gen": bool(case_data.get("require_image_gen", case_data.get("require_image_generation",False))),
        "regenerate_role_masters": list(case_data.get("regenerate_role_masters") or []),
        "plan_issues": plan_issues,
        "diagnostics": diagnostics,
    }

    image_gen_plan = compile_image_gen_plan(
        figures_plan, style_cfg, export_catalog, res_manifest, ref_files=ref_files, frozen_evidence=frozen_evidence
    )

    atomic_write_json(work_dir / "style_config.json", style_cfg)
    atomic_write_json(work_dir / "asset_stage_mapping.json", asset_stage_mapping)
    atomic_write_json(work_dir / "series_plan.json", series_plan)
    atomic_write_json(work_dir / "image_gen_plan.json", image_gen_plan)

    if publish_configs_to_output:
        atomic_write_json(output_dir / "style_config.json", style_cfg)
        atomic_write_json(output_dir / "asset_stage_mapping.json", asset_stage_mapping)

    discovery_report = {
        "case_id": series_plan["case_id"],
        "series_id": series_id,
        "style_id": style_cfg["style_id"],
        "selected_image_route": res_manifest.get("selected_image_route", "deterministic_svg_only"),
        "reference_figures_found": [str(f) for f in ref_files],
        "reused_existing_style_config": existing_style_cfg is not None,
        "reused_existing_asset_mapping": existing_asset_map is not None,
        "deduplicated_paired_previews_count": len(paired_preview_rasters),
        "inherited_object_asset_bindings": series_object_bindings,
        "stage_local_overrides": {k: v for k, v in stage_override_bindings.items() if v},
        "external_assets_loaded": [aid for aid, e in export_catalog.items() if e["source_kind"] != "builtin_vector"],
        "builtin_assets_ready": [aid for aid, e in export_catalog.items() if e["source_kind"] == "builtin_vector"],
        "raster_panels_detected": [fp["figure_id"] for fp in figures_plan if fp["action"] == "unify_raster"],
        "unassigned_disk_figures": unassigned_disk_figures,
        "actionable_issues": plan_issues,
        "diagnostics": diagnostics,
        "ordered_stages": [
            {
                "order": i + 1,
                "figure_id": fp["figure_id"],
                "operation": fp["operation"],
                "action": fp["action"],
                "old_source": fp.get("old_source"),
                "source_svg": fp.get("source_svg"),
                "source_raster": fp.get("source_raster"),
                "output_svg": fp["output_svg"],
                "output_png": fp["output_png"],
                "layout_orientation": fp.get("layout_orientation"),
                "expected_node_count": fp.get("expected_node_count"),
                "required_assets": fp["required_assets"],
            }
            for i, fp in enumerate(figures_plan)
        ],
        "figures_discovered": [
            {
                "figure_id": fp["figure_id"],
                "operation": fp["operation"],
                "action": fp["action"],
                "source_svg": fp.get("source_svg"),
                "source_raster": fp.get("source_raster"),
                "output_svg": fp["output_svg"],
                "output_png": fp["output_png"],
                "required_assets": fp["required_assets"],
            }
            for fp in figures_plan
        ],
        "resources_manifest": {
            "present": res_manifest.get("present", False),
            "selected_image_route": res_manifest.get("selected_image_route", "deterministic_svg_only"),
            "image_gen_tools": [
                {
                    "name": t["name"],
                    "transport": t["transport"],
                    "supported_operations": t["supported_operations"],
                    "accepted_inputs": t["accepted_inputs"],
                    "status": t["status"],
                }
                for t in res_manifest.get("image_gen_tools", [])
            ],
            "unsupported_descriptors": res_manifest.get("unsupported_descriptors", []),
        },
        "generated_plan_path": str(work_dir / "series_plan.json"),
    }
    atomic_write_json(work_dir / "discovery_report.json", discovery_report)
    return {
        "style_config": style_cfg,
        "asset_stage_mapping": asset_stage_mapping,
        "series_plan": series_plan,
        "image_gen_plan": image_gen_plan,
        "frozen_evidence": frozen_evidence,
        "discovery_report": discovery_report,
    }


# ---------------------------------------------------------------------------
# Plan Patcher & JSON-Pointer Validator (`validate-plan`)
# ---------------------------------------------------------------------------


def validate_and_patch_plan(
    plan_path: Path,
    patch_path: Path | None = None,
    output_dir: Path | None = None,
    strict_explicit_edges: bool = True,
) -> dict[str, Any]:
    """Apply ID-keyed or JSON-pointer patches to `series_plan.json` and validate all bindings, edges, counts & paths."""
    plan = json.loads(plan_path.read_text(encoding="utf-8-sig"))
    plan_dir = plan_path.parent
    full_catalog = load_full_asset_catalog_for_plan(plan, plan_dir)

    if patch_path and patch_path.is_file():
        pdata = json.loads(patch_path.read_text(encoding="utf-8-sig"))
        if not isinstance(pdata, dict):
            raise ValueError("Plan patch must be a JSON object")

        # 1. RFC-6902 pointer patches (`{"patches": [{"path": "/figures/0/auto_chain", "value": true}]}`)
        if isinstance(pdata.get("patches"), list):
            for entry in pdata["patches"]:
                if isinstance(entry, dict) and entry.get("path"):
                    set_json_pointer(plan, str(entry["path"]), entry.get("value"))

        # 2. Style config partial overrides
        if isinstance(pdata.get("style_config"), dict):
            for sec_k, sec_v in pdata["style_config"].items():
                if isinstance(sec_v, dict) and isinstance(plan["style_config"].get(sec_k), dict):
                    plan["style_config"][sec_k].update(sec_v)
                else:
                    plan["style_config"][sec_k] = sec_v

        for top_k in ("style_config_output", "asset_mapping_output", "series_id"):
            if top_k in pdata:
                plan[top_k] = pdata[top_k]

        # 3. Stable-ID keyed figure patches (`{"figures": {"stage_02": {...}}}` or `[{"figure_id": "stage_02", ...}]`)
        raw_fig_patches = pdata.get("figures")
        fig_patch_items: list[dict[str, Any]] = []
        if isinstance(raw_fig_patches, dict):
            for fid_k, fval in raw_fig_patches.items():
                if isinstance(fval, dict):
                    d = copy.deepcopy(fval)
                    d.setdefault("figure_id", str(fid_k))
                    fig_patch_items.append(d)
        elif isinstance(raw_fig_patches, list):
            fig_patch_items = [copy.deepcopy(x) for x in raw_fig_patches if isinstance(x, dict)]

        fig_index_by_id = {str(f["figure_id"]): i for i, f in enumerate(plan.get("figures", []))}
        for fp_patch in fig_patch_items:
            target_id = str(fp_patch.get("replaces_target") or fp_patch.get("figure_id") or "")
            if fp_patch.get("remove") is True and target_id in fig_index_by_id:
                del plan["figures"][fig_index_by_id[target_id]]
                fig_index_by_id = {str(f["figure_id"]): i for i, f in enumerate(plan["figures"])}
                continue
            if target_id in fig_index_by_id:
                cur_fig = plan["figures"][fig_index_by_id[target_id]]
                # Merge node-level patches by stable `id` if `nodes_patch` is a dict, or replace `nodes` if list
                if isinstance(fp_patch.get("nodes"), dict):
                    nd_by_id = {str(n["id"]): n for n in cur_fig.get("nodes", [])}
                    for nk, nv in fp_patch["nodes"].items():
                        if nk in nd_by_id and isinstance(nv, dict):
                            nd_by_id[nk].update(nv)
                            if "asset_count" in nv or "count" in nv:
                                nd_by_id[nk]["explicit_count"] = True
                    fp_patch = {k: v for k, v in fp_patch.items() if k != "nodes"}
                for k, v in fp_patch.items():
                    cur_fig[k] = v
                if "edges" in fp_patch or fp_patch.get("auto_chain") is True:
                    cur_fig["_explicit_edges"] = True
                cur_fig.pop("_unresolved_replacement", None)
            else:
                fp_patch.setdefault("operation", "add")
                fp_patch.setdefault("action", "synthesize_new")
                fp_patch.setdefault("output_svg", f"figures/{slugify_id(target_id or 'added')}.svg")
                fp_patch.setdefault("output_png", str(Path(fp_patch["output_svg"]).with_suffix(".png")).replace("\\", "/"))
                fp_patch.setdefault("render_png", True)
                plan.setdefault("figures", []).append(fp_patch)
                fig_index_by_id = {str(f["figure_id"]): i for i, f in enumerate(plan["figures"])}

        plan["plan_reviewed"] = True

    # Validate the resulting plan with JSON-pointer precision
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    figures = plan.get("figures") or []
    if not figures:
        errors.append({"pointer": "/figures", "code": "empty_figures_list", "detail": "Series plan contains zero figures."})

    out_root = (output_dir or Path(plan.get("style_config_path") or "/app/output/style_config.json").parent).resolve()
    reserved_result = out_root / "result.json"
    claimed_paths: dict[Path, str] = {}

    def _check_out_path(rel_or_abs: str, ptr: str) -> Path | None:
        p = Path(rel_or_abs)
        cand = p.resolve() if p.is_absolute() else (out_root / p).resolve()
        if not (cand == out_root or out_root in cand.parents):
            errors.append({"pointer": ptr, "code": "path_escapes_output_dir", "detail": f"Path '{rel_or_abs}' escapes {out_root}."})
            return None
        if cand == reserved_result:
            errors.append({"pointer": ptr, "code": "reserved_result_json_collision", "detail": f"Path '{rel_or_abs}' collides with result.json."})
            return None
        if cand in claimed_paths:
            errors.append({"pointer": ptr, "code": "output_path_collision", "detail": f"Path '{cand}' collides with {claimed_paths[cand]}."})
            return None
        claimed_paths[cand] = ptr
        return cand

    _check_out_path(plan.get("style_config_output") or "style_config.json", "/style_config_output")
    _check_out_path(plan.get("asset_mapping_output") or "asset_stage_mapping.json", "/asset_mapping_output")

    seen_fids: set[str] = set()
    for idx, fp in enumerate(figures):
        ptr = f"/figures/{idx}"
        fid = str(fp.get("figure_id") or "").strip()
        if not fid:
            errors.append({"pointer": f"{ptr}/figure_id", "code": "empty_figure_id", "detail": "figure_id must be non-empty."})
        elif fid in seen_fids:
            errors.append({"pointer": f"{ptr}/figure_id", "code": "duplicate_figure_id", "detail": f"Duplicate figure_id '{fid}'."})
        seen_fids.add(fid)

        if fp.get("_unresolved_replacement"):
            errors.append({"pointer": f"{ptr}/replaces_target", "code": "unresolved_replacement_target", "detail": f"Replacement target for '{fid}' could not be resolved."})

        act = fp.get("action")
        if act not in {"unify_existing", "unify_raster", "synthesize_new", "replace_figure", "hybrid_image_edit", "pure_png"}:
            errors.append({"pointer": f"{ptr}/action", "code": "invalid_action", "detail": f"Unsupported action {act!r}."})

        sp = None
        if act != "pure_png":
            sp = _check_out_path(str(fp.get("output_svg") or ""), f"{ptr}/output_svg")
        if fp.get("render_png", True) or act == "pure_png":
            raw_png = fp.get("output_png") or (str(Path(fp["output_svg"]).with_suffix(".png")) if fp.get("output_svg") else "")
            _check_out_path(str(raw_png), f"{ptr}/output_png")
        elif sp is not None and fp.get("output_png"):
            pass

        if act == "unify_existing":
            if not fp.get("source_svg") or not Path(fp["source_svg"]).is_file():
                errors.append({"pointer": f"{ptr}/source_svg", "code": "missing_source_svg", "detail": f"source_svg missing on disk: {fp.get('source_svg')}"})
        elif act == "unify_raster":
            if not fp.get("source_raster") or not Path(fp["source_raster"]).is_file():
                errors.append({"pointer": f"{ptr}/source_raster", "code": "missing_source_raster", "detail": f"source_raster missing on disk: {fp.get('source_raster')}"})
        elif act in {"synthesize_new", "replace_figure"}:
            nodes = fp.get("nodes") or []
            if not nodes:
                errors.append({"pointer": f"{ptr}/nodes", "code": "missing_nodes", "detail": f"Synthesized stage '{fid}' requires non-empty `nodes`."})
            node_ids: set[str] = set()
            for n_i, nd in enumerate(nodes):
                nid = str(nd.get("id") or "")
                if not nid or nid in node_ids:
                    errors.append({"pointer": f"{ptr}/nodes/{n_i}/id", "code": "duplicate_or_empty_node_id", "detail": f"Invalid or duplicate node id '{nid}'."})
                node_ids.add(nid)
                naid = str(nd.get("asset_id") or "")
                if naid and naid not in full_catalog and int(nd.get("asset_count", 1)) > 0:
                    errors.append({"pointer": f"{ptr}/nodes/{n_i}/asset_id", "code": "unknown_node_asset_id", "detail": f"Node '{nid}' references unknown asset_id '{naid}'."})

            has_explicit_edges = ("edges" in fp and fp.get("_explicit_edges") is not False) or fp.get("auto_chain") is True
            if strict_explicit_edges and len(nodes) >= 2 and not has_explicit_edges and not fp.get("edges"):
                errors.append(
                    {
                        "pointer": f"{ptr}/edges",
                        "code": "missing_explicit_edges_or_auto_chain",
                        "detail": f"Stage '{fid}' has {len(nodes)} nodes; provide explicit `edges` (even `[]`) or set `auto_chain: true`.",
                    }
                )
            elif len(nodes) >= 2 and not fp.get("_explicit_edges") and not fp.get("auto_chain"):
                warnings.append(
                    {
                        "pointer": f"{ptr}/edges",
                        "code": "implicit_auto_chain",
                        "detail": f"Stage '{fid}' uses provisional sequential chain; confirm `edges` or set `auto_chain: true`.",
                    }
                )
            if fp.get("auto_chain") is True and not fp.get("edges") and len(nodes) >= 2:
                fp["edges"] = [
                    {"from": nodes[k]["id"], "to": nodes[k + 1]["id"], "label": "", "style": "solid", "bidirectional": False}
                    for k in range(len(nodes) - 1)
                ]

            for e_i, ed in enumerate(fp.get("edges") or []):
                if str(ed.get("from")) not in node_ids or str(ed.get("to")) not in node_ids:
                    errors.append(
                        {
                            "pointer": f"{ptr}/edges/{e_i}",
                            "code": "unresolved_edge_endpoint",
                            "detail": f"Edge {ed.get('from')} -> {ed.get('to')} references unknown node ID (valid={sorted(node_ids)}).",
                        }
                    )

        # Validate required_assets existence & check per-node explicit count conflicts
        nodes = fp.get("nodes") or []
        for r_i, ra in enumerate(fp.get("required_assets") or []):
            aid = str(ra.get("asset_id") or "")
            rcnt = int(ra.get("required_count", 1))
            if rcnt < 0:
                errors.append({"pointer": f"{ptr}/required_assets/{r_i}/required_count", "code": "negative_count", "detail": "required_count cannot be negative."})
            if rcnt > 0 and aid not in full_catalog:
                errors.append({"pointer": f"{ptr}/required_assets/{r_i}/asset_id", "code": "unknown_asset_id", "detail": f"Unknown asset_id '{aid}'."})
            if nodes:
                otype_l = str(ra.get("object_type") or "").lower()
                if ra.get("node_id") is not None:
                    matching_nodes = [n for n in nodes if str(n["id"]) == str(ra["node_id"])]
                    if not matching_nodes:
                        errors.append({"pointer": f"{ptr}/required_assets/{r_i}/node_id",
                                       "code": "unknown_target_node", "detail": str(ra["node_id"])})
                    matching_nodes = [n for n in matching_nodes if n.get("asset_id") == aid]
                else:
                    matching_nodes = [n for n in nodes if n.get("asset_id") == aid and
                                      str(n.get("object_type") or "").lower() == otype_l]
                    if not matching_nodes:
                        matching_nodes = [n for n in nodes if n.get("asset_id") == aid]
                if matching_nodes and all(n.get("explicit_count") for n in matching_nodes):
                    explicit_sum = sum(int(n.get("asset_count", 0)) for n in matching_nodes)
                    if explicit_sum != rcnt:
                        errors.append(
                            {
                                "pointer": f"{ptr}/required_assets/{r_i}/required_count",
                                "code": "node_vs_figure_count_conflict",
                                "detail": f"Explicit per-node counts sum to {explicit_sum} on {[n['id'] for n in matching_nodes]}, conflicting with figure required_count={rcnt}.",
                            }
                        )

    plan["plan_issues"] = errors + warnings
    if patch_path and patch_path.is_file() and not errors:
        atomic_write_json(plan_path, plan)
        # Refresh image_gen_plan after validated patch
        res_m = load_resources_manifest([plan_dir])
        ev_p = plan_dir / str(plan.get("frozen_evidence_ref") or "frozen_source_evidence.json")
        f_ev = json.loads(ev_p.read_text(encoding="utf-8")) if ev_p.is_file() else {}
        ig_plan = compile_image_gen_plan(plan.get("figures", []), plan["style_config"], full_catalog, res_m, frozen_evidence=f_ev)
        atomic_write_json(plan_dir / "image_gen_plan.json", ig_plan)

    return {
        "valid": len(errors) == 0,
        "plan_path": str(plan_path),
        "plan_reviewed": bool(plan.get("plan_reviewed")),
        "errors": errors,
        "warnings": warnings,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Extract style tokens, compile SVG/raster assets, freeze evidence & build series plan (v3)")
    ap.add_argument("--case", type=Path, default=Path("/input/case.json"))
    ap.add_argument("--work", type=Path, default=Path("/app/work"))
    ap.add_argument("--output", type=Path, default=Path("/app/output"))
    ap.add_argument("--input-dir", type=Path, default=None)
    ap.add_argument("--reset", action="store_true")
    args = ap.parse_args()
    res = discover_and_extract(args.case, args.work, args.output, args.input_dir, reset=args.reset)
    print(json.dumps(res["discovery_report"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
