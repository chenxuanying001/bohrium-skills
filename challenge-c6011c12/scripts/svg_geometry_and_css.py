#!/usr/bin/env python3
"""Shared SVG Geometry, Viewport Transform, Standards-Aware CSS Cascade & Glyph Measurement Engine (v3).

Fixes all v2 geometry and CSS fidelity gaps:
1. Full numeric length parser (`parse_numeric_px`) supporting leading signs, `.5`, exponents (`1e-2`),
   and SVG/CSS physical & relative units (`px`, `pt`, `pc`, `in`, `cm`, `mm`, `em`, `ex`, `%`).
2. Full 2D affine matrix algebra (`_mat_mul`, `_apply_mat`, `invert_affine`) + exact SVG `viewBox` and
   `preserveAspectRatio` (`none`, `xMin/xMid/xMax` x `YMin/YMid/YMax` + `meet`/`slice`) viewport mapping,
   including nested `<svg>` viewports.
3. Full SVG `<path>` sampler supporting `M/m`, `L/l`, `H/h`, `V/v`, `C/c`, reflected cubic `S/s`,
   `Q/q`, reflected quadratic `T/t`, W3C F.6.5 elliptical arcs `A/a`, and `Z/z`, plus start/end tangents.
4. Standards-aware CSS cascade (`compute_cascaded_styles`) resolving inheritance, presentation attributes,
   selector specificity `(id, class/attr, tag)`, document rule order (independent of element `class` token
   order!), compound/descendant/child combinators, inline `style`, and `!important` overrides.
5. Collision-free internal ID namespacing (`namespace_svg_fragment_ids`) covering attributes, inline styles,
   embedded `<style>` blocks, and quoted/spaced `url( '#id' )` references without slug collisions.
6. TrueType glyph width measurement (`measure_text_px`) for non-clipping scientific formulas and CJK text.
"""
from __future__ import annotations

import functools
import hashlib
import math
import os
import re
import xml.etree.ElementTree as ET
from typing import Any

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"

NON_RENDERED_CONTAINERS = {"defs", "symbol", "marker", "clipPath", "mask", "pattern", "style", "metadata", "title", "desc"}
SHAPE_TAGS = {"rect", "circle", "ellipse", "polygon", "path"}

INHERITABLE_SVG_PROPS = (
    "fill",
    "fill-opacity",
    "fill-rule",
    "stroke",
    "stroke-width",
    "stroke-opacity",
    "stroke-dasharray",
    "stroke-dashoffset",
    "stroke-linecap",
    "stroke-linejoin",
    "stroke-miterlimit",
    "font-family",
    "font-size",
    "font-weight",
    "font-style",
    "text-anchor",
    "visibility",
    "color",
    "letter-spacing",
)

PRESENTATION_SVG_PROPS = INHERITABLE_SVG_PROPS + (
    "opacity",
    "display",
    "rx",
    "ry",
    "clip-path",
    "mask",
    "filter",
    "marker-start",
    "marker-mid",
    "marker-end",
    "baseline-shift",
    "dominant-baseline",
    "stop-color",
    "stop-opacity",
)

NAMED_COLORS = {
    "white": "#FFFFFF",
    "black": "#000000",
    "red": "#DC2626",
    "blue": "#2563EB",
    "navy": "#1E3A8A",
    "teal": "#0D9488",
    "green": "#16A34A",
    "orange": "#EA580C",
    "amber": "#D97706",
    "yellow": "#CA8A04",
    "purple": "#7C3AED",
    "violet": "#7C3AED",
    "gray": "#64748B",
    "grey": "#64748B",
    "silver": "#CBD5E1",
    "darkgray": "#475569",
    "darkgrey": "#475569",
    "lightgray": "#E2E8F0",
    "lightgrey": "#E2E8F0",
    "cyan": "#06B6D4",
    "magenta": "#DB2777",
    "brown": "#92400E",
    "maroon": "#880000",
    "indigo": "#4B0082",
    "darkgreen": "#006400",
    "darkblue": "#00008B",
    "darkred": "#8B0000",
}

Affine2D = tuple[float, float, float, float, float, float]  # (a, b, c, d, e, f)
IDENTITY_AFFINE: Affine2D = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

_NUM_UNIT_RE = re.compile(r"^\s*([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)\s*([a-zA-Z%]*)\s*$")
_FLOAT_TOKEN_RE = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_PATH_TOKEN_RE = re.compile(r"[a-zA-Z]|[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def local_tag(elem: ET.Element) -> str:
    t = elem.tag
    return t.split("}", 1)[1] if "}" in t else t


def slugify_id(raw: str) -> str:
    """Keep ordinary lowercase IDs. Disambiguate lossy conversions such as 图甲/图乙 and CO/Co."""
    value = str(raw).strip()
    token = re.sub(r"[^a-zA-Z0-9_-]+", "_", value).strip("_").lower() or "item"
    if value == token and len(token) <= 64:
        return token
    return token[:48] + "-" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


def normalize_hex_color(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    s = raw.strip().lower()
    if not s or s in {"none", "transparent", "inherit", "currentcolor"} or s.startswith("url("):
        return None
    if s in NAMED_COLORS:
        return NAMED_COLORS[s]
    m6 = re.match(r"^#([0-9a-f]{6})(?:[0-9a-f]{2})?$", s)
    if m6:
        return f"#{m6.group(1).upper()}"
    m3 = re.match(r"^#([0-9a-f]{3})$", s)
    if m3:
        c = m3.group(1).upper()
        return f"#{c[0]*2}{c[1]*2}{c[2]*2}"
    m_rgb = re.match(r"^rgba?\(\s*([0-9.]+%?)\s*,\s*([0-9.]+%?)\s*,\s*([0-9.]+%?)", s)
    if m_rgb:
        vals: list[int] = []
        for g in m_rgb.groups():
            if g.endswith("%"):
                vals.append(max(0, min(255, int(round(float(g[:-1]) * 2.55)))))
            else:
                vals.append(max(0, min(255, int(round(float(g))))))
        return f"#{vals[0]:02X}{vals[1]:02X}{vals[2]:02X}"
    return None


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{max(0, min(255, r)):02X}{max(0, min(255, g)):02X}{max(0, min(255, b)):02X}"


def lighten_hex(hex_color: str, white_blend: float = 0.86) -> str:
    r, g, b = hex_to_rgb(hex_color)
    nr = int(round(r + (255 - r) * white_blend))
    ng = int(round(g + (255 - g) * white_blend))
    nb = int(round(b + (255 - b) * white_blend))
    return rgb_to_hex(nr, ng, nb)


def darken_hex(hex_color: str, factor: float = 0.25) -> str:
    r, g, b = hex_to_rgb(hex_color)
    return rgb_to_hex(int(round(r * (1.0 - factor))), int(round(g * (1.0 - factor))), int(round(b * (1.0 - factor))))


def parse_numeric_px(
    raw: Any,
    default: float,
    container_px: float | None = None,
    font_px: float | None = None,
) -> float:
    """Parse signed SVG/CSS numbers (`.5`, `-0.35em`, `1.2e2`, `70%`, `12pt`, `10mm`) into user/CSS px."""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        val = float(raw)
        return val if math.isfinite(val) else default
    if not isinstance(raw, str):
        return default
    s = raw.strip()
    if not s:
        return default
    m = _NUM_UNIT_RE.match(s)
    if not m:
        m_any = _FLOAT_TOKEN_RE.search(s)
        if not m_any:
            return default
        val = float(m_any.group(0))
        unit = s[m_any.end():].strip().lower()
    else:
        val = float(m.group(1))
        unit = m.group(2).lower()
    if not math.isfinite(val):
        return default
    if unit in ("", "px"):
        return val
    if unit == "pt":
        return val * (96.0 / 72.0)
    if unit == "pc":
        return val * 16.0
    if unit == "in":
        return val * 96.0
    if unit == "cm":
        return val * (96.0 / 2.54)
    if unit == "mm":
        return val * (96.0 / 25.4)
    if unit in ("em", "rem"):
        return val * (font_px if font_px is not None else 12.5)
    if unit == "ex":
        return val * 0.5 * (font_px if font_px is not None else 12.5)
    if unit == "%":
        if container_px is not None:
            return (val / 100.0) * container_px
        if font_px is not None:
            return (val / 100.0) * font_px
        return (val / 100.0) * default
    return val


def parse_number_list(raw: str | None) -> list[float]:
    if not raw:
        return []
    return [float(m.group(0)) for m in _FLOAT_TOKEN_RE.finditer(raw)]


def parse_viewbox(vb_raw: str | None, fallback_w: float = 800.0, fallback_h: float = 400.0) -> tuple[float, float, float, float]:
    nums = parse_number_list(vb_raw)
    if len(nums) >= 4 and nums[2] > 0 and nums[3] > 0:
        return (nums[0], nums[1], nums[2], nums[3])
    return (0.0, 0.0, max(1.0, fallback_w), max(1.0, fallback_h))


# ---------------------------------------------------------------------------
# 2D Affine Algebra & Viewport Transform (`viewBox` + `preserveAspectRatio`)
# ---------------------------------------------------------------------------


def mat_mul(m1: Affine2D, m2: Affine2D) -> Affine2D:
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def apply_mat(m: Affine2D, x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return (a * x + c * y + e, b * x + d * y + f)


def invert_affine(m: Affine2D) -> Affine2D:
    a, b, c, d, e, f = m
    det = a * d - b * c
    if abs(det) < 1e-12:
        return IDENTITY_AFFINE
    inv_det = 1.0 / det
    na = d * inv_det
    nb = -b * inv_det
    nc = -c * inv_det
    nd = a * inv_det
    ne = -(na * e + nc * f)
    nf = -(nb * e + nd * f)
    return (na, nb, nc, nd, ne, nf)


def affine_to_svg_transform(m: Affine2D) -> str:
    if all(abs(m[i] - IDENTITY_AFFINE[i]) < 1e-6 for i in range(6)):
        return ""
    return f"matrix({m[0]:.6f},{m[1]:.6f},{m[2]:.6f},{m[3]:.6f},{m[4]:.3f},{m[5]:.3f})"


def parse_transform_matrix(transform_str: str | None) -> Affine2D:
    if not transform_str:
        return IDENTITY_AFFINE
    cur = IDENTITY_AFFINE
    for m in re.finditer(r"(translate|scale|rotate|skewX|skewY|matrix)\s*\(([^)]+)\)", transform_str):
        kind = m.group(1)
        nums = parse_number_list(m.group(2))
        if not nums:
            continue
        sub = IDENTITY_AFFINE
        if kind == "translate":
            tx = nums[0]
            ty = nums[1] if len(nums) > 1 else 0.0
            sub = (1.0, 0.0, 0.0, 1.0, tx, ty)
        elif kind == "scale":
            sx = nums[0]
            sy = nums[1] if len(nums) > 1 else sx
            sub = (sx, 0.0, 0.0, sy, 0.0, 0.0)
        elif kind == "rotate":
            rad = math.radians(nums[0])
            cs, sn = math.cos(rad), math.sin(rad)
            if len(nums) >= 3:
                cx, cy = nums[1], nums[2]
                sub = mat_mul(mat_mul((1.0, 0.0, 0.0, 1.0, cx, cy), (cs, sn, -sn, cs, 0.0, 0.0)), (1.0, 0.0, 0.0, 1.0, -cx, -cy))
            else:
                sub = (cs, sn, -sn, cs, 0.0, 0.0)
        elif kind == "skewX":
            sub = (1.0, 0.0, math.tan(math.radians(nums[0])), 1.0, 0.0, 0.0)
        elif kind == "skewY":
            sub = (1.0, math.tan(math.radians(nums[0])), 0.0, 1.0, 0.0, 0.0)
        elif kind == "matrix" and len(nums) >= 6:
            sub = (nums[0], nums[1], nums[2], nums[3], nums[4], nums[5])
        cur = mat_mul(cur, sub)
    return cur


def compute_viewport_matrix(
    vx: float,
    vy: float,
    vw: float,
    vh: float,
    x: float,
    y: float,
    w: float,
    h: float,
    preserve_aspect_ratio: str | None = "xMidYMid meet",
) -> Affine2D:
    """Compute exact W3C SVG 1.1 Section 7.8 `viewBox` + `preserveAspectRatio` transform matrix."""
    vw = max(1e-6, vw)
    vh = max(1e-6, vh)
    if w <= 0 or h <= 0:
        return (1.0, 0.0, 0.0, 1.0, x - vx, y - vy)

    par = (preserve_aspect_ratio or "xMidYMid meet").strip()
    tokens = [t for t in par.split() if t != "defer"]
    align = tokens[0] if tokens else "xMidYMid"
    meet_or_slice = tokens[1].lower() if len(tokens) > 1 else "meet"

    sx = w / vw
    sy = h / vh
    if align.lower() != "none":
        scale = max(sx, sy) if meet_or_slice == "slice" else min(sx, sy)
        sx = sy = scale

    tx = x - vx * sx
    ty = y - vy * sy
    if align.lower() != "none":
        rem_x = w - vw * sx
        rem_y = h - vh * sy
        if "xMid" in align:
            tx += rem_x * 0.5
        elif "xMax" in align:
            tx += rem_x
        if "YMid" in align:
            ty += rem_y * 0.5
        elif "YMax" in align:
            ty += rem_y

    return (sx, 0.0, 0.0, sy, tx, ty)


# ---------------------------------------------------------------------------
# Full SVG `<path>` Sampler (`C/c`, `S/s`, `Q/q`, `T/t`, `A/a` W3C F.6.5)
# ---------------------------------------------------------------------------


def _sample_elliptical_arc(
    x1: float,
    y1: float,
    rx: float,
    ry: float,
    phi_deg: float,
    large_arc: int,
    sweep: int,
    x2: float,
    y2: float,
    steps: int = 12,
) -> list[tuple[float, float]]:
    if (abs(x1 - x2) < 1e-9 and abs(y1 - y2) < 1e-9) or rx == 0 or ry == 0:
        return [(x2, y2)]
    rx = abs(rx)
    ry = abs(ry)
    phi = math.radians(phi_deg % 360.0)
    cos_p, sin_p = math.cos(phi), math.sin(phi)

    dx2 = (x1 - x2) * 0.5
    dy2 = (y1 - y2) * 0.5
    x1p = cos_p * dx2 + sin_p * dy2
    y1p = -sin_p * dx2 + cos_p * dy2

    lam = (x1p * x1p) / (rx * rx) + (y1p * y1p) / (ry * ry)
    if lam > 1.0:
        sq_l = math.sqrt(lam)
        rx *= sq_l
        ry *= sq_l

    rx2, ry2 = rx * rx, ry * ry
    x1p2, y1p2 = x1p * x1p, y1p * y1p
    denom = rx2 * y1p2 + ry2 * x1p2
    if denom <= 1e-12:
        return [(x2, y2)]
    num = max(0.0, rx2 * ry2 - denom)
    coef = math.sqrt(num / denom)
    if bool(large_arc) == bool(sweep):
        coef = -coef
    cxp = coef * (rx * y1p / ry)
    cyp = coef * (-ry * x1p / rx)

    cx = cos_p * cxp - sin_p * cyp + (x1 + x2) * 0.5
    cy = sin_p * cxp + cos_p * cyp + (y1 + y2) * 0.5

    def _vec_angle(ux: float, uy: float, vx: float, vy: float) -> float:
        dot = ux * vx + uy * vy
        mag = max(1e-12, math.hypot(ux, uy) * math.hypot(vx, vy))
        ang = math.acos(max(-1.0, min(1.0, dot / mag)))
        return -ang if (ux * vy - uy * vx) < 0 else ang

    vx1, vy1 = (x1p - cxp) / rx, (y1p - cyp) / ry
    vx2, vy2 = (-x1p - cxp) / rx, (-y1p - cyp) / ry
    theta1 = _vec_angle(1.0, 0.0, vx1, vy1)
    dtheta = _vec_angle(vx1, vy1, vx2, vy2)
    if not sweep and dtheta > 0:
        dtheta -= 2.0 * math.pi
    elif sweep and dtheta < 0:
        dtheta += 2.0 * math.pi

    out: list[tuple[float, float]] = []
    n_steps = max(4, steps)
    for k in range(1, n_steps + 1):
        th = theta1 + dtheta * (k / n_steps)
        ct, st = math.cos(th), math.sin(th)
        px = cos_p * (rx * ct) - sin_p * (ry * st) + cx
        py = sin_p * (rx * ct) + cos_p * (ry * st) + cy
        out.append((px, py))
    return out


def sample_path_points(d_attr: str) -> tuple[list[tuple[float, float]], bool]:
    """Sample all SVG path commands (`M/L/H/V/C/S/Q/T/A/Z`) accurately with reflected control points and true arcs."""
    if not d_attr:
        return [], False
    tokens = _PATH_TOKEN_RE.findall(d_attr)
    if not tokens:
        return [], False

    pts: list[tuple[float, float]] = []
    any_closed = False
    cmd = "M"
    prev_cmd = ""
    cx, cy = 0.0, 0.0
    sx0, sy0 = 0.0, 0.0
    last_cubic_ctrl: tuple[float, float] | None = None
    last_quad_ctrl: tuple[float, float] | None = None

    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok[0].isalpha():
            cmd = tok
            i += 1
            if cmd in ("Z", "z"):
                any_closed = True
                cx, cy = sx0, sy0
                pts.append((cx, cy))
                prev_cmd = cmd
                last_cubic_ctrl = None
                last_quad_ctrl = None
            continue
        try:
            if cmd in ("M", "L"):
                if i + 1 >= n:
                    break
                cx, cy = float(tokens[i]), float(tokens[i + 1])
                pts.append((cx, cy))
                if cmd == "M":
                    sx0, sy0 = cx, cy
                    cmd = "L"
                last_cubic_ctrl = None
                last_quad_ctrl = None
                prev_cmd = "L"
                i += 2
            elif cmd in ("m", "l"):
                if i + 1 >= n:
                    break
                cx += float(tokens[i])
                cy += float(tokens[i + 1])
                pts.append((cx, cy))
                if cmd == "m":
                    sx0, sy0 = cx, cy
                    cmd = "l"
                last_cubic_ctrl = None
                last_quad_ctrl = None
                prev_cmd = "l"
                i += 2
            elif cmd == "H":
                cx = float(tokens[i])
                pts.append((cx, cy))
                last_cubic_ctrl = None
                last_quad_ctrl = None
                prev_cmd = cmd
                i += 1
            elif cmd == "h":
                cx += float(tokens[i])
                pts.append((cx, cy))
                last_cubic_ctrl = None
                last_quad_ctrl = None
                prev_cmd = cmd
                i += 1
            elif cmd == "V":
                cy = float(tokens[i])
                pts.append((cx, cy))
                last_cubic_ctrl = None
                last_quad_ctrl = None
                prev_cmd = cmd
                i += 1
            elif cmd == "v":
                cy += float(tokens[i])
                pts.append((cx, cy))
                last_cubic_ctrl = None
                last_quad_ctrl = None
                prev_cmd = cmd
                i += 1
            elif cmd in ("C", "c"):
                if i + 5 >= n:
                    break
                rel = cmd == "c"
                ox, oy = (cx, cy) if rel else (0.0, 0.0)
                x1, y1 = ox + float(tokens[i]), oy + float(tokens[i + 1])
                x2, y2 = ox + float(tokens[i + 2]), oy + float(tokens[i + 3])
                x3, y3 = ox + float(tokens[i + 4]), oy + float(tokens[i + 5])
                for step in range(1, 13):
                    t = step / 12.0
                    mt = 1.0 - t
                    pts.append(
                        (
                            mt**3 * cx + 3 * mt**2 * t * x1 + 3 * mt * t**2 * x2 + t**3 * x3,
                            mt**3 * cy + 3 * mt**2 * t * y1 + 3 * mt * t**2 * y2 + t**3 * y3,
                        )
                    )
                cx, cy = x3, y3
                last_cubic_ctrl = (x2, y2)
                last_quad_ctrl = None
                prev_cmd = cmd
                i += 6
            elif cmd in ("S", "s"):
                if i + 3 >= n:
                    break
                rel = cmd == "s"
                ox, oy = (cx, cy) if rel else (0.0, 0.0)
                if prev_cmd in ("C", "c", "S", "s") and last_cubic_ctrl is not None:
                    x1 = 2.0 * cx - last_cubic_ctrl[0]
                    y1 = 2.0 * cy - last_cubic_ctrl[1]
                else:
                    x1, y1 = cx, cy
                x2, y2 = ox + float(tokens[i]), oy + float(tokens[i + 1])
                x3, y3 = ox + float(tokens[i + 2]), oy + float(tokens[i + 3])
                for step in range(1, 13):
                    t = step / 12.0
                    mt = 1.0 - t
                    pts.append(
                        (
                            mt**3 * cx + 3 * mt**2 * t * x1 + 3 * mt * t**2 * x2 + t**3 * x3,
                            mt**3 * cy + 3 * mt**2 * t * y1 + 3 * mt * t**2 * y2 + t**3 * y3,
                        )
                    )
                cx, cy = x3, y3
                last_cubic_ctrl = (x2, y2)
                last_quad_ctrl = None
                prev_cmd = cmd
                i += 4
            elif cmd in ("Q", "q"):
                if i + 3 >= n:
                    break
                rel = cmd == "q"
                ox, oy = (cx, cy) if rel else (0.0, 0.0)
                x1, y1 = ox + float(tokens[i]), oy + float(tokens[i + 1])
                x2, y2 = ox + float(tokens[i + 2]), oy + float(tokens[i + 3])
                for step in range(1, 11):
                    t = step / 10.0
                    mt = 1.0 - t
                    pts.append((mt**2 * cx + 2 * mt * t * x1 + t**2 * x2, mt**2 * cy + 2 * mt * t * y1 + t**2 * y2))
                cx, cy = x2, y2
                last_quad_ctrl = (x1, y1)
                last_cubic_ctrl = None
                prev_cmd = cmd
                i += 4
            elif cmd in ("T", "t"):
                if i + 1 >= n:
                    break
                rel = cmd == "t"
                ox, oy = (cx, cy) if rel else (0.0, 0.0)
                if prev_cmd in ("Q", "q", "T", "t") and last_quad_ctrl is not None:
                    x1 = 2.0 * cx - last_quad_ctrl[0]
                    y1 = 2.0 * cy - last_quad_ctrl[1]
                else:
                    x1, y1 = cx, cy
                x2, y2 = ox + float(tokens[i]), oy + float(tokens[i + 1])
                for step in range(1, 11):
                    t = step / 10.0
                    mt = 1.0 - t
                    pts.append((mt**2 * cx + 2 * mt * t * x1 + t**2 * x2, mt**2 * cy + 2 * mt * t * y1 + t**2 * y2))
                cx, cy = x2, y2
                last_quad_ctrl = (x1, y1)
                last_cubic_ctrl = None
                prev_cmd = cmd
                i += 2
            elif cmd in ("A", "a"):
                if i + 6 >= n:
                    break
                rel = cmd == "a"
                rx, ry = float(tokens[i]), float(tokens[i + 1])
                rot = float(tokens[i + 2])
                larc = int(round(float(tokens[i + 3])))
                swp = int(round(float(tokens[i + 4])))
                nx = (cx + float(tokens[i + 5])) if rel else float(tokens[i + 5])
                ny = (cy + float(tokens[i + 6])) if rel else float(tokens[i + 6])
                arc_pts = _sample_elliptical_arc(cx, cy, rx, ry, rot, larc, swp, nx, ny, steps=14)
                pts.extend(arc_pts)
                cx, cy = nx, ny
                last_cubic_ctrl = None
                last_quad_ctrl = None
                prev_cmd = cmd
                i += 7
            else:
                i += 1
        except (ValueError, IndexError):
            i += 1

    return pts, any_closed


# ---------------------------------------------------------------------------
# Standards-Aware CSS Cascade (Specificity, Rule Order, Combinators, !important)
# ---------------------------------------------------------------------------


def parse_inline_style_declarations(style_str: str | None) -> tuple[dict[str, str], dict[str, str]]:
    """Return `(normal_props, important_props)` from an inline `style` attribute."""
    normal: dict[str, str] = {}
    important: dict[str, str] = {}
    if not style_str:
        return normal, important
    cleaned = re.sub(r"/\*.*?\*/", "", style_str, flags=re.DOTALL)
    for chunk in cleaned.split(";"):
        if ":" not in chunk:
            continue
        k, v = chunk.split(":", 1)
        k_clean = k.strip().lower()
        v_clean = v.strip()
        if not k_clean or not v_clean:
            continue
        if re.search(r"!\s*important\s*$", v_clean, flags=re.IGNORECASE):
            v_val = re.sub(r"!\s*important\s*$", "", v_clean, flags=re.IGNORECASE).strip()
            if v_val:
                important[k_clean] = v_val
                normal.pop(k_clean, None)
        else:
            if k_clean not in important:
                normal[k_clean] = v_clean
    return normal, important


def parse_inline_style(style_str: str | None) -> dict[str, str]:
    n, imp = parse_inline_style_declarations(style_str)
    out = dict(n)
    out.update(imp)
    return out


def _parse_compound_selector(
    sel_token: str,
) -> tuple[str | None, str | None, list[str], list[tuple[str, str | None]], tuple[int, int, int]] | None:
    """Parse a compound selector like `rect.node#n1[data-role="catalyst"]` into `(tag, id, classes, attrs, (a, b, c))`."""
    s = sel_token.strip()
    if not s or "::" in s or any(ch in s for ch in ("+", "~")):
        return None
    attrs: list[tuple[str, str | None]] = []
    for am in re.finditer(r"\[\s*([a-zA-Z0-9_:-]+)(?:\s*=\s*['\"]?([^'\"\]]*)['\"]?)?\s*\]", s):
        attrs.append((am.group(1), am.group(2)))
    s_no_attr = re.sub(r"\[[^\]]+\]", "", s)
    if ":" in s_no_attr:
        return None
    tag_m = re.match(r"^([a-zA-Z0-9_-]+|\*)", s_no_attr)
    tag_name: str | None = None
    if tag_m:
        raw_t = tag_m.group(1)
        tag_name = None if raw_t == "*" else raw_t.lower()
    ids = re.findall(r"#([a-zA-Z0-9_-]+)", s_no_attr)
    classes = re.findall(r"\.([a-zA-Z0-9_-]+)", s_no_attr)
    id_val = ids[0] if len(ids) == 1 else ("__impossible__" if len(ids) > 1 else None)
    spec = (len(ids), len(classes) + len(attrs), 1 if (tag_name is not None) else 0)
    return (tag_name, id_val, classes, attrs, spec)


def _tokenize_selector_chain(selector: str) -> tuple[list[tuple[str, Any]], tuple[int, int, int]] | None:
    """Parse descendant (`A B`) and child (`A > B`) selector chains."""
    norm = re.sub(r"\s*>\s*", " > ", selector.strip())
    parts = [p for p in norm.split() if p]
    if not parts:
        return None
    chain: list[tuple[str, Any]] = []
    comb = ""
    a_tot = b_tot = c_tot = 0
    for p in parts:
        if p == ">":
            comb = ">"
            continue
        parsed = _parse_compound_selector(p)
        if parsed is None:
            return None
        chain.append((comb, parsed))
        a_tot += parsed[4][0]
        b_tot += parsed[4][1]
        c_tot += parsed[4][2]
        comb = " "
    return chain, (a_tot, b_tot, c_tot)


def _matches_compound(elem: ET.Element, comp: tuple[str | None, str | None, list[str], list[tuple[str, str | None]], tuple[int, int, int]]) -> bool:
    tag_name, id_val, classes, attrs, _ = comp
    if tag_name is not None and local_tag(elem).lower() != tag_name:
        return False
    if id_val is not None and (elem.get("id") or "") != id_val:
        return False
    if classes:
        el_classes = set((elem.get("class") or "").split())
        if not all(c in el_classes for c in classes):
            return False
    for ak, av in attrs:
        ev = elem.get(ak)
        if ev is None:
            return False
        if av is not None and ev != av:
            return False
    return True


def _matches_selector_chain(
    elem: ET.Element,
    chain: list[tuple[str, tuple[str | None, str | None, list[str], tuple[int, int, int]]]],
    parent_map: dict[ET.Element, ET.Element],
) -> bool:
    if not chain or not _matches_compound(elem, chain[-1][1]):
        return False
    cur = elem
    idx = len(chain) - 1
    while idx > 0:
        comb = chain[idx][0]
        prev_comp = chain[idx - 1][1]
        if comb == ">":
            par = parent_map.get(cur)
            if par is None or not _matches_compound(par, prev_comp):
                return False
            cur = par
        else:
            par = parent_map.get(cur)
            matched_anc = None
            while par is not None:
                if _matches_compound(par, prev_comp):
                    matched_anc = par
                    break
                par = parent_map.get(par)
            if matched_anc is None:
                return False
            cur = matched_anc
        idx -= 1
    return True


def parse_svg_stylesheet_rules(root: ET.Element) -> list[dict[str, Any]]:
    """Extract ordered CSS rule records supporting combinators, specificity, and `!important`."""
    rules: list[dict[str, Any]] = []
    order = 0
    for elem in root.iter():
        if local_tag(elem) == "style" and elem.text:
            cleaned = re.sub(r"/\*.*?\*/", "", elem.text, flags=re.DOTALL)
            cleaned = re.sub(r"@import[^;]+;", "", cleaned)
            for m in re.finditer(r"([^{}@]+)\{([^}]*)\}", cleaned):
                normal_decls, imp_decls = parse_inline_style_declarations(m.group(2))
                if not normal_decls and not imp_decls:
                    continue
                for raw_sel in m.group(1).split(","):
                    s_trim = raw_sel.strip()
                    if not s_trim:
                        continue
                    tok_res = _tokenize_selector_chain(s_trim)
                    if tok_res is None:
                        continue
                    chain, spec = tok_res
                    rules.append(
                        {
                            "selector": s_trim,
                            "chain": chain,
                            "specificity": spec,
                            "order": order,
                            "normal": normal_decls,
                            "important": imp_decls,
                        }
                    )
                    order += 1
    return rules


def compute_cascaded_styles(
    root: ET.Element,
    stylesheet_rules: list[dict[str, Any]] | None = None,
) -> tuple[dict[ET.Element, dict[str, str]], dict[ET.Element, ET.Element]]:
    """Compute exact cascaded styles and parent map across the entire SVG tree in one top-down pass."""
    rules = stylesheet_rules if stylesheet_rules is not None else parse_svg_stylesheet_rules(root)
    parent_map: dict[ET.Element, ET.Element] = {ch: p for p in root.iter() for ch in list(p)}
    computed: dict[ET.Element, dict[str, str]] = {}

    def _walk(node: ET.Element, parent_style: dict[str, str]) -> None:
        eff: dict[str, str] = {}
        # 1. Inherited properties from parent
        for ip in INHERITABLE_SVG_PROPS:
            if ip in parent_style:
                eff[ip] = parent_style[ip]

        # 2. Presentation attributes on element (specificity 0, overridden by ANY matching CSS rule)
        for attr in PRESENTATION_SVG_PROPS:
            val = node.get(attr)
            if val is not None:
                eff[attr] = str(val).strip()

        # 3. Matching stylesheet normal rules sorted by `(specificity, document_order)`
        matched_rules = [r for r in rules if _matches_selector_chain(node, r["chain"], parent_map)]
        matched_rules.sort(key=lambda r: (r["specificity"], r["order"]))
        for r in matched_rules:
            for k, v in r["normal"].items():
                if v.lower() == "inherit" and k in parent_style:
                    eff[k] = parent_style[k]
                else:
                    eff[k] = v

        # 4. Inline `style` normal declarations
        in_norm, in_imp = parse_inline_style_declarations(node.get("style"))
        for k, v in in_norm.items():
            if v.lower() == "inherit" and k in parent_style:
                eff[k] = parent_style[k]
            else:
                eff[k] = v

        # 5. Matching stylesheet `!important` rules sorted by `(specificity, document_order)`
        for r in matched_rules:
            for k, v in r["important"].items():
                eff[k] = v

        # 6. Inline `style` `!important` declarations
        for k, v in in_imp.items():
            eff[k] = v

        # Resolve relative `font-size` (`%` or `em`) against parent `font-size` immediately so children inherit exact px
        parent_fs = parse_numeric_px(parent_style.get("font-size"), 12.5)
        if "font-size" in eff:
            raw_fs = eff["font-size"].strip()
            if raw_fs.endswith(("%", "em", "rem", "ex", "pt")):
                resolved_fs = parse_numeric_px(raw_fs, parent_fs, container_px=parent_fs, font_px=parent_fs)
                eff["font-size"] = f"{resolved_fs:.2f}".rstrip("0").rstrip(".")

        computed[node] = eff
        for ch in list(node):
            _walk(ch, eff)

    _walk(root, {"font-size": "12.5"})
    return computed, parent_map


def is_element_effectively_hidden(
    elem: ET.Element,
    cascaded_styles: dict[ET.Element, dict[str, str]],
    parent_map: dict[ET.Element, ET.Element],
) -> bool:
    """Return True if `elem` or any ancestor is inside `<defs>`, `display:none`, `visibility:hidden`, or `opacity:0`."""
    cur: ET.Element | None = elem
    while cur is not None:
        tag = local_tag(cur)
        if tag in NON_RENDERED_CONTAINERS:
            return True
        st = cascaded_styles.get(cur, {})
        disp = (st.get("display") or cur.get("display") or "").strip().lower()
        if disp == "none":
            return True
        opa_raw = st.get("opacity") or cur.get("opacity")
        if opa_raw is not None and parse_numeric_px(opa_raw, 1.0) <= 0.005:
            return True
        cur = parent_map.get(cur)
    el_st = cascaded_styles.get(elem, {})
    vis = (el_st.get("visibility") or elem.get("visibility") or "").strip().lower()
    if vis in {"hidden", "collapse"}:
        return True
    return False


# ---------------------------------------------------------------------------
# Collision-Free Internal ID Namespacing (Quotes/Spaces `url( '#id' )` Safe)
# ---------------------------------------------------------------------------

_URL_REF_RE = re.compile(r"url\(\s*(['\"]?)#([^)'\"\s]+)\1\s*\)")


def extract_id_references_from_text(raw: str) -> set[str]:
    refs: set[str] = set()
    for m in _URL_REF_RE.finditer(raw):
        refs.add(m.group(2))
    for m in re.finditer(r"(?:xlink:)?href\s*=\s*['\"]#([^'\"]+)['\"]", raw):
        refs.add(m.group(1))
    return refs


def namespace_svg_fragment_ids(elem: ET.Element, prefix: str, skip_root: bool = False) -> dict[str, str]:
    """Collision-free ID namespacing across attributes, inline `style`, and `<style>` blocks."""
    id_map: dict[str, str] = {}
    used_new_ids: set[str] = set()
    for node in elem.iter():
        if skip_root and node is elem:
            continue
        old_id = node.get("id")
        if old_id:
            # Local fragment names are already disambiguated by the sequence below.
            base_new = f"{prefix}__{slugify_id(old_id.lower())}"
            cand_new = base_new
            seq = 2
            while cand_new in used_new_ids:
                cand_new = f"{base_new}_{seq}"
                seq += 1
            used_new_ids.add(cand_new)
            id_map[old_id] = cand_new
            node.set("id", cand_new)
    if not id_map:
        return id_map

    def _rewrite_value(val: str) -> str:
        if val.startswith("#") and val[1:] in id_map:
            return f"#{id_map[val[1:]]}"

        def _repl_url(m: re.Match[str]) -> str:
            target = m.group(2)
            return f"url(#{id_map[target]})" if target in id_map else m.group(0)

        return _URL_REF_RE.sub(_repl_url, val)

    for node in elem.iter():
        for k, v in list(node.attrib.items()):
            if k == "id":
                continue
            nv = _rewrite_value(v)
            if nv != v:
                node.set(k, nv)
        if local_tag(node) == "style" and node.text:
            nt = _rewrite_value(node.text)
            for old_id, new_id in id_map.items():
                nt = re.sub(rf"#({re.escape(old_id)})(?![a-zA-Z0-9_-])", f"#{new_id}", nt)
            node.text = nt
    return id_map


# ---------------------------------------------------------------------------
# TrueType Glyph Measurement & Unified World Bounding Boxes / Transforms
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=64)
def load_measurement_font(px_size: int, has_cjk: bool = False) -> Any:
    try:
        from PIL import ImageFont
    except Exception:
        return None
    cjk_first = [
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
    ]
    latin_first = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/calibri.ttf",
    ]
    for fp in (cjk_first + latin_first) if has_cjk else (latin_first + cjk_first):
        if os.path.isfile(fp):
            try:
                return ImageFont.truetype(fp, max(8, px_size))
            except Exception:
                continue
    return None


def measure_text_px(text: str, font_px: float, bold: bool = False) -> float:
    """Measure rendered horizontal pixel advance of `text` using TrueType metrics with CJK/formula fallback."""
    s = (text or "").strip()
    if not s:
        return 0.0
    has_cjk = any("\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f" for ch in s)
    fnt = load_measurement_font(max(8, int(round(font_px))), has_cjk=has_cjk)
    if fnt is not None:
        try:
            length = float(fnt.getlength(s))
            return length * (1.05 if bold else 1.01)
        except Exception:
            try:
                bb = fnt.getbbox(s)
                return float(bb[2] - bb[0]) * (1.05 if bold else 1.01)
            except Exception:
                pass
    w = 0.0
    for ch in s:
        oc = ord(ch)
        if "\u4e00" <= ch <= "\u9fff":
            w += font_px * 1.0
        elif oc < 128:
            w += font_px * (0.64 if ch.isupper() else (0.34 if ch in "il.,:;|!()[] " else 0.56))
        else:
            w += font_px * 0.65
    return w * (1.06 if bold else 1.0)


def element_local_bbox(
    elem: ET.Element,
    eff_style: dict[str, str] | None = None,
    viewport_wh: tuple[float, float] = (800.0, 400.0),
) -> tuple[float, float, float, float] | None:
    tag = local_tag(elem)
    vw, vh = viewport_wh
    st = eff_style or {}
    fs = parse_numeric_px(st.get("font-size") or elem.get("font-size"), 12.5)

    if tag in {"rect", "use", "image"}:
        x = parse_numeric_px(elem.get("x"), 0.0, container_px=vw, font_px=fs)
        y = parse_numeric_px(elem.get("y"), 0.0, container_px=vh, font_px=fs)
        w = parse_numeric_px(elem.get("width"), 0.0, container_px=vw, font_px=fs)
        h = parse_numeric_px(elem.get("height"), 0.0, container_px=vh, font_px=fs)
        if w <= 0 and h <= 0 and tag == "use":
            w, h = 36.0, 36.0
        return (x, y, x + w, y + h) if (w > 0 or h > 0) else None
    if tag == "circle":
        cx = parse_numeric_px(elem.get("cx"), 0.0, container_px=vw, font_px=fs)
        cy = parse_numeric_px(elem.get("cy"), 0.0, container_px=vh, font_px=fs)
        diag = math.hypot(vw, vh) / math.sqrt(2.0)
        r = parse_numeric_px(elem.get("r"), 0.0, container_px=diag, font_px=fs)
        return (cx - r, cy - r, cx + r, cy + r) if r > 0 else None
    if tag == "ellipse":
        cx = parse_numeric_px(elem.get("cx"), 0.0, container_px=vw, font_px=fs)
        cy = parse_numeric_px(elem.get("cy"), 0.0, container_px=vh, font_px=fs)
        rx = parse_numeric_px(elem.get("rx"), 0.0, container_px=vw, font_px=fs)
        ry = parse_numeric_px(elem.get("ry"), 0.0, container_px=vh, font_px=fs)
        return (cx - rx, cy - ry, cx + rx, cy + ry) if (rx > 0 or ry > 0) else None
    if tag in {"polygon", "polyline"}:
        nums = parse_number_list(elem.get("points"))
        if len(nums) >= 4:
            xs = nums[0::2]
            ys = nums[1::2]
            return (min(xs), min(ys), max(xs), max(ys))
        return None
    if tag == "line":
        x1 = parse_numeric_px(elem.get("x1"), 0.0, container_px=vw, font_px=fs)
        y1 = parse_numeric_px(elem.get("y1"), 0.0, container_px=vh, font_px=fs)
        x2 = parse_numeric_px(elem.get("x2"), 0.0, container_px=vw, font_px=fs)
        y2 = parse_numeric_px(elem.get("y2"), 0.0, container_px=vh, font_px=fs)
        return (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
    if tag == "path":
        pts, _ = sample_path_points(elem.get("d") or "")
        if not pts:
            return None
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return (min(xs), min(ys), max(xs), max(ys))
    if tag == "text":
        x = parse_numeric_px(elem.get("x"), 0.0, container_px=vw, font_px=fs)
        y = parse_numeric_px(elem.get("y"), 0.0, container_px=vh, font_px=fs)
        txt = re.sub(r"\s+", " ", "".join(elem.itertext()).strip())
        if not txt:
            return None
        fw = str(st.get("font-weight") or elem.get("font-weight") or "400")
        est_w = max(8.0, measure_text_px(txt, fs, bold=(fw in {"bold", "700", "800", "900"})))
        anchor = (st.get("text-anchor") or elem.get("text-anchor") or "start").strip().lower()
        if anchor == "middle":
            return (x - est_w * 0.5, y - fs * 0.9, x + est_w * 0.5, y + fs * 0.3)
        if anchor == "end":
            return (x - est_w, y - fs * 0.9, x, y + fs * 0.3)
        return (x, y - fs * 0.9, x + est_w, y + fs * 0.3)
    return None


def compute_world_geometry(
    root: ET.Element,
    cascaded_styles: dict[ET.Element, dict[str, str]] | None = None,
) -> tuple[
    dict[ET.Element, tuple[float, float, float, float]],
    dict[ET.Element, Affine2D],
    dict[ET.Element, ET.Element],
]:
    """Single authoritative geometry pass computing world bboxes, world transforms (including nested `<svg>`
    `viewBox` + `preserveAspectRatio` mappings!), and parent links.
    """
    styles = cascaded_styles if cascaded_styles is not None else compute_cascaded_styles(root)[0]
    bboxes: dict[ET.Element, tuple[float, float, float, float]] = {}
    world_mats: dict[ET.Element, Affine2D] = {}
    parents: dict[ET.Element, ET.Element] = {}

    root_w = parse_numeric_px(root.get("width"), 800.0)
    root_h = parse_numeric_px(root.get("height"), 400.0)
    rvx, rvy, rvw, rvh = parse_viewbox(root.get("viewBox"), root_w, root_h)

    def _walk(
        node: ET.Element,
        cur_mat: Affine2D,
        vp_wh: tuple[float, float],
        is_root: bool = False,
    ) -> tuple[float, float, float, float] | None:
        tag = local_tag(node)
        if tag in NON_RENDERED_CONTAINERS:
            return None

        nmat = mat_mul(cur_mat, parse_transform_matrix(node.get("transform")))
        cur_vp = vp_wh

        # Apply nested `<svg>` viewport mapping (`x, y, width, height, viewBox, preserveAspectRatio`)
        if tag == "svg" and not is_root:
            nx = parse_numeric_px(node.get("x"), 0.0, container_px=vp_wh[0])
            ny = parse_numeric_px(node.get("y"), 0.0, container_px=vp_wh[1])
            nw = parse_numeric_px(node.get("width"), vp_wh[0], container_px=vp_wh[0])
            nh = parse_numeric_px(node.get("height"), vp_wh[1], container_px=vp_wh[1])
            if node.get("viewBox"):
                svx, svy, svw, svh = parse_viewbox(node.get("viewBox"), nw, nh)
                vp_mat = compute_viewport_matrix(svx, svy, svw, svh, nx, ny, nw, nh, node.get("preserveAspectRatio"))
                nmat = mat_mul(nmat, vp_mat)
                cur_vp = (svw, svh)
            else:
                if nx != 0.0 or ny != 0.0:
                    nmat = mat_mul(nmat, (1.0, 0.0, 0.0, 1.0, nx, ny))
                cur_vp = (nw, nh)

        world_mats[node] = nmat
        st = styles.get(node, {})
        lb = element_local_bbox(node, st, cur_vp)
        agg: list[tuple[float, float, float, float]] = []
        if lb is not None:
            x0, y0, x1, y1 = lb
            corners = [apply_mat(nmat, cx, cy) for cx, cy in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
            agg.append(
                (
                    min(p[0] for p in corners),
                    min(p[1] for p in corners),
                    max(p[0] for p in corners),
                    max(p[1] for p in corners),
                )
            )
        for ch in list(node):
            parents[ch] = node
            if local_tag(ch) == "tspan":
                world_mats[ch] = nmat
                continue
            cb = _walk(ch, nmat, cur_vp, is_root=False)
            if cb is not None:
                agg.append(cb)
        if not agg:
            return None
        wb = (
            min(b[0] for b in agg),
            min(b[1] for b in agg),
            max(b[2] for b in agg),
            max(b[3] for b in agg),
        )
        bboxes[node] = wb
        return wb

    _walk(root, IDENTITY_AFFINE, (rvw, rvh), is_root=True)
    return bboxes, world_mats, parents


def connector_endpoints_and_tangents_world(
    elem: ET.Element,
    world_mat: Affine2D,
) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]] | None:
    """Return `(start_pt, end_pt, start_dir_unit, end_dir_unit)` in world coordinates for open connectors."""
    tag = local_tag(elem)
    pts: list[tuple[float, float]] = []
    if tag == "line":
        p1 = apply_mat(world_mat, parse_numeric_px(elem.get("x1"), 0.0), parse_numeric_px(elem.get("y1"), 0.0))
        p2 = apply_mat(world_mat, parse_numeric_px(elem.get("x2"), 0.0), parse_numeric_px(elem.get("y2"), 0.0))
        pts = [p1, p2]
    elif tag == "polyline":
        nums = parse_number_list(elem.get("points"))
        if len(nums) >= 4:
            pts = [apply_mat(world_mat, nums[k], nums[k + 1]) for k in range(0, len(nums) - 1, 2)]
    elif tag == "path":
        raw_pts, is_closed = sample_path_points(elem.get("d") or "")
        if not is_closed and len(raw_pts) >= 2:
            pts = [apply_mat(world_mat, px, py) for px, py in raw_pts]
    if len(pts) < 2:
        return None

    def _unit(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
        dx, dy = b[0] - a[0], b[1] - a[1]
        d = math.hypot(dx, dy)
        return (dx / d, dy / d) if d > 1e-6 else (1.0, 0.0)

    # Find first distinct point from start and last distinct point before end for reliable tangents
    s_next = next((p for p in pts[1:] if math.hypot(p[0] - pts[0][0], p[1] - pts[0][1]) > 0.5), pts[-1])
    e_prev = next((p for p in reversed(pts[:-1]) if math.hypot(pts[-1][0] - p[0], pts[-1][1] - p[1]) > 0.5), pts[0])
    return pts[0], pts[-1], _unit(pts[0], s_next), _unit(e_prev, pts[-1])


def infer_layout_orientation_from_nodes(
    centers: list[tuple[float, float]],
    default_ori: str = "horizontal",
) -> str:
    """Detect `grid` (multi-row AND multi-column 2D arrangement, e.g. wide 2x3 grid!) before 1D span checks."""
    if len(centers) < 2:
        return default_ori
    xs = sorted(c[0] for c in centers)
    ys = sorted(c[1] for c in centers)
    x_span = xs[-1] - xs[0]
    y_span = ys[-1] - ys[0]

    # Cluster distinct X columns and Y rows using adaptive tolerance
    if len(centers) >= 4 and x_span >= 40.0 and y_span >= 40.0:
        x_tol = max(22.0, x_span * 0.18)
        y_tol = max(22.0, y_span * 0.18)
        x_clusters: list[float] = []
        for xv in xs:
            if not x_clusters or abs(xv - x_clusters[-1]) > x_tol:
                x_clusters.append(xv)
        y_clusters: list[float] = []
        for yv in ys:
            if not y_clusters or abs(yv - y_clusters[-1]) > y_tol:
                y_clusters.append(yv)
        if len(x_clusters) >= 2 and len(y_clusters) >= 2:
            return "grid"

    if x_span >= max(24.0, 1.30 * y_span):
        return "horizontal"
    if y_span >= max(24.0, 1.30 * x_span):
        return "vertical"
    return "grid"
