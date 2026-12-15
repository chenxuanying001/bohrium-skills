#!/usr/bin/env python3
"""Obstacle-Aware Scientific Typography Layout Solver & Surgical Vector/Raster Renderer.

Handles:
1. SVG figures: XML AST `<text>`/`<tspan>` surgical editing with cumulative 2D affine transform support,
   enclosing `<rect>` container detection, PyMuPDF non-text obstacle rasterization, and 100% non-text AST invariance.
2. Raster figures (PNG/JPG/WEBP) & PDFs: border-crossing stroke-protected connected-component glyph erasure,
   local background diffusion inpainting (preserving colored/shaded containers and nearby lines/arrows),
   ray-cast free-space/container discovery, and crisp per-glyph FreeType CJK+Latin+Math rendering.
3. Global layout optimization: group font-size harmonization (preventing unbalanced font sizes), Voronoi
   anchor ownership (preserving callout/pointer semantics), obstacle avoidance, and zero label-to-label overlap.
4. Image-Gen Guardrail (`composite_guard`): restores 100% of non-target pixels outside edited text masks
   when post-processing candidate outputs from external image-generation/editing models.
"""
from __future__ import annotations

import copy
import math
import re
from collections import deque
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from font_engine import FontStack
from text_rules import (
    audit_scientific_accuracy,
    compose_expected_label_text,
    has_cjk,
    wrap_label_lines,
)

try:
    import pymupdf as fitz  # type: ignore
except ImportError:  # pragma: no cover
    import fitz  # type: ignore

from lxml import etree  # type: ignore


# ---------------------------------------------------------------------------
# Geometry & Affine Transform Helpers
# ---------------------------------------------------------------------------

def bbox_iou(a: list[float], b: list[float]) -> float:
    ix0 = max(a[0], b[0])
    iy0 = max(a[1], b[1])
    ix1 = min(a[2], b[2])
    iy1 = min(a[3], b[3])
    iw = max(0.0, ix1 - ix0)
    ih = max(0.0, iy1 - iy0)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    denom = area_a + area_b - inter
    return float(inter / denom) if denom > 0.0 else 0.0


def bbox_overlap_area(a: list[float], b: list[float], pad: float = 0.0) -> float:
    ix0 = max(a[0] - pad, b[0] - pad)
    iy0 = max(a[1] - pad, b[1] - pad)
    ix1 = min(a[2] + pad, b[2] + pad)
    iy1 = min(a[3] + pad, b[3] + pad)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    return float((ix1 - ix0) * (iy1 - iy0))


def bbox_point_dist_sq(box: list[float], pt: tuple[float, float]) -> float:
    px, py = pt
    cx = min(max(px, box[0]), box[2])
    cy = min(max(py, box[1]), box[3])
    return float((px - cx) ** 2 + (py - cy) ** 2)


def normalize_input_bbox(raw: Any, canvas_w: float, canvas_h: float) -> list[float] | None:
    """Parse flexible bbox formats `[x0,y0,x1,y1]`, `{x,y,width,height}`, or normalized `[0..1]`."""
    vals: list[float] | None = None
    if isinstance(raw, (list, tuple)) and len(raw) == 4:
        try:
            vals = [float(x) for x in raw]
        except (TypeError, ValueError):
            return None
    elif isinstance(raw, dict):
        try:
            if all(k in raw for k in ("x0", "y0", "x1", "y1")):
                vals = [float(raw["x0"]), float(raw["y0"]), float(raw["x1"]), float(raw["y1"])]
            elif all(k in raw for k in ("left", "top", "right", "bottom")):
                vals = [float(raw["left"]), float(raw["top"]), float(raw["right"]), float(raw["bottom"])]
            elif "x" in raw and "y" in raw and ("width" in raw or "w" in raw) and ("height" in raw or "h" in raw):
                x = float(raw["x"])
                y = float(raw["y"])
                w = float(raw.get("width", raw.get("w", 0)))
                h = float(raw.get("height", raw.get("h", 0)))
                vals = [x, y, x + w, y + h]
        except (TypeError, ValueError):
            return None
    if not vals:
        return None
    x0, y0, x1, y1 = vals
    if x1 < x0:
        x0, x1 = x1, x0
    if y1 < y0:
        y0, y1 = y1, y0
    # Normalized [0..1] detection
    if 0.0 <= x0 and x1 <= 1.0001 and 0.0 <= y0 and y1 <= 1.0001 and canvas_w > 10 and canvas_h > 10:
        x0, x1 = x0 * canvas_w, x1 * canvas_w
        y0, y1 = y0 * canvas_h, y1 * canvas_h
    x0 = max(0.0, min(canvas_w - 1.0, x0))
    y0 = max(0.0, min(canvas_h - 1.0, y0))
    x1 = max(x0 + 1.0, min(canvas_w, x1))
    y1 = max(y0 + 1.0, min(canvas_h, y1))
    return [x0, y0, x1, y1]


def parse_css_color(color_str: str | None, default_rgba: tuple[int, int, int, int] = (20, 24, 31, 255)) -> tuple[int, int, int, int]:
    if not color_str or not isinstance(color_str, str):
        return default_rgba
    s = color_str.strip().lower()
    if s in ("none", "transparent", ""):
        return default_rgba
    named = {
        "black": (0, 0, 0, 255),
        "white": (255, 255, 255, 255),
        "red": (214, 39, 40, 255),
        "blue": (31, 119, 180, 255),
        "green": (44, 160, 44, 255),
        "gray": (110, 110, 110, 255),
        "grey": (110, 110, 110, 255),
        "navy": (15, 45, 95, 255),
        "darkred": (150, 20, 20, 255),
    }
    if s in named:
        return named[s]
    if s.startswith("#"):
        hx = s[1:]
        if len(hx) == 3:
            hx = "".join(ch * 2 for ch in hx)
        if len(hx) == 6:
            try:
                return (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16), 255)
            except ValueError:
                return default_rgba
    m = re.match(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)", s)
    if m:
        return (min(255, int(m.group(1))), min(255, int(m.group(2))), min(255, int(m.group(3))), 255)
    return default_rgba


def _mat_mul(m1: tuple[float, ...], m2: tuple[float, ...]) -> tuple[float, ...]:
    """Multiply 2D affine matrices `(a, b, c, d, e, f)` representing `[[a,c,e],[b,d,f],[0,0,1]]`."""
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


def _mat_apply(m: tuple[float, ...], x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return (a * x + c * y + e, b * x + d * y + f)


def _mat_inv(m: tuple[float, ...]) -> tuple[float, ...]:
    a, b, c, d, e, f = m
    det = a * d - b * c
    if abs(det) < 1e-12:
        return (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    inv_det = 1.0 / det
    na = d * inv_det
    nb = -b * inv_det
    nc = -c * inv_det
    nd = a * inv_det
    ne = -(na * e + nc * f)
    nf = -(nb * e + nd * f)
    return (na, nb, nc, nd, ne, nf)


def parse_svg_transform(transform_str: str | None) -> tuple[float, ...]:
    mat = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    if not transform_str:
        return mat
    for fn, args_s in re.findall(r"([a-zA-Z]+)\s*\(([^)]*)\)", transform_str):
        nums = [float(v) for v in re.findall(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", args_s)]
        fn_low = fn.lower()
        sub = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        if fn_low == "translate" and nums:
            tx = nums[0]
            ty = nums[1] if len(nums) > 1 else 0.0
            sub = (1.0, 0.0, 0.0, 1.0, tx, ty)
        elif fn_low == "scale" and nums:
            sx = nums[0]
            sy = nums[1] if len(nums) > 1 else sx
            sub = (sx, 0.0, 0.0, sy, 0.0, 0.0)
        elif fn_low == "matrix" and len(nums) >= 6:
            sub = (nums[0], nums[1], nums[2], nums[3], nums[4], nums[5])
        elif fn_low == "rotate" and nums:
            ang = math.radians(nums[0])
            ca, sa = math.cos(ang), math.sin(ang)
            if len(nums) >= 3:
                cx, cy = nums[1], nums[2]
                sub = _mat_mul(_mat_mul((1, 0, 0, 1, cx, cy), (ca, sa, -sa, ca, 0, 0)), (1, 0, 0, 1, -cx, -cy))
            else:
                sub = (ca, sa, -sa, ca, 0.0, 0.0)
        mat = _mat_mul(mat, sub)
    return mat


# ---------------------------------------------------------------------------
# Global Group-Harmonized Anti-Collision Layout Solver
# ---------------------------------------------------------------------------

def solve_global_layout(
    canvas_w: float,
    canvas_h: float,
    targets: list[dict[str, Any]],
    fixed_text_bboxes: list[list[float]],
    obstacle_mask: np.ndarray,
    font_stack: FontStack,
    typography_cfg: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Compute balanced line breaks, harmonized group font sizes, and zero-overlap placements."""
    cfg = typography_cfg or {}
    min_font_floor = float(cfg.get("min_font_size", 8.0))
    secondary_scale = float(cfg.get("bilingual_secondary_scale", 0.88))
    line_gap_ratio = float(cfg.get("line_gap_ratio", 0.18))
    pad_px = float(cfg.get("label_padding_px", 3.5))

    mask_h, mask_w = obstacle_mask.shape[:2]
    sx_mask = mask_w / max(1.0, canvas_w)
    sy_mask = mask_h / max(1.0, canvas_h)

    # Integral image (summed-area table) over obstacle_mask for O(1) candidate rectangle collision scoring!
    obs_int = np.pad(obstacle_mask.astype(np.int32), ((1, 0), (1, 0)), mode="constant").cumsum(axis=0).cumsum(axis=1)

    def _obstacle_count(box: list[float], ignore_box: list[float] | None = None) -> int:
        mx0 = max(0, min(mask_w, int(round(box[0] * sx_mask))))
        my0 = max(0, min(mask_h, int(round(box[1] * sy_mask))))
        mx1 = max(mx0, min(mask_w, int(round(box[2] * sx_mask))))
        my1 = max(my0, min(mask_h, int(round(box[3] * sy_mask))))
        if mx1 <= mx0 or my1 <= my0:
            return 0
        cnt = int(obs_int[my1, mx1] - obs_int[my0, mx1] - obs_int[my1, mx0] + obs_int[my0, mx0])
        if ignore_box is not None and cnt > 0:
            ix0 = max(mx0, min(mask_w, int(round(ignore_box[0] * sx_mask))))
            iy0 = max(my0, min(mask_h, int(round(ignore_box[1] * sy_mask))))
            ix1 = max(ix0, min(mask_w, int(round(ignore_box[2] * sx_mask))))
            iy1 = max(iy0, min(mask_h, int(round(ignore_box[3] * sy_mask))))
            if ix1 > ix0 and iy1 > iy0:
                cnt -= int(obs_int[iy1, ix1] - obs_int[iy0, ix1] - obs_int[iy1, ix0] + obs_int[iy0, ix0])
        return max(0, cnt)

    # Step 1: Determine optimal initial font_px and wrap width per target
    for t in targets:
        orig_px = float(t.get("orig_font_px", 14.0))
        min_px = max(min_font_floor, round(orig_px * 0.58, 1))
        if orig_px < min_font_floor:
            min_px = max(6.5, orig_px * 0.85)
        t["min_allowed_px"] = min_px

        cbox = t.get("container_bbox")
        fbox = t.get("free_span_bbox")
        orig_bb = t["orig_bbox"]
        orig_w = max(24.0, orig_bb[2] - orig_bb[0])

        if cbox is not None:
            inner_pad_x = max(8.0, min(18.0, (cbox[2] - cbox[0]) * 0.075))
            inner_pad_y = max(5.0, min(12.0, (cbox[3] - cbox[1]) * 0.08))
            avail_w = max(24.0, (cbox[2] - cbox[0]) - 2.0 * inner_pad_x)
            avail_h = max(14.0, (cbox[3] - cbox[1]) - 2.0 * inner_pad_y)
        else:
            free_w = (fbox[2] - fbox[0] - 8.0) if fbox is not None else (canvas_w * 0.36)
            avail_w = max(orig_w * 1.45, min(canvas_w * 0.44, max(free_w, 130.0)))
            avail_h = canvas_h * 0.28

        t["avail_w"] = avail_w
        t["avail_h"] = avail_h

        # Try candidate font sizes from orig_px down to min_px
        is_bi = (t["composed"]["language_mode"] == "bilingual" and bool(t["composed"].get("secondary_text")))
        start_px = orig_px * (0.94 if is_bi else 1.0)
        chosen_px = min_px
        chosen_lines: list[dict[str, Any]] = []
        chosen_geom: dict[str, Any] = {}

        cand_sizes = []
        cur = start_px
        while cur >= min_px - 0.05:
            cand_sizes.append(round(max(min_px, cur), 2))
            cur -= max(0.5, orig_px * 0.05)
        if not cand_sizes or cand_sizes[-1] > min_px:
            cand_sizes.append(round(min_px, 2))

        for sz in cand_sizes:
            lines = wrap_label_lines(
                t["composed"],
                avail_w,
                measure_primary_fn=lambda s, _sz=sz: font_stack.measure_line(s, _sz)[0],
                measure_secondary_fn=lambda s, _sz=sz: font_stack.measure_line(s, max(6.5, _sz * secondary_scale))[0],
                max_lines_per_lang=3,
            )
            geom = font_stack.measure_block(lines, sz, secondary_scale, line_gap_ratio)
            chosen_px, chosen_lines, chosen_geom = sz, lines, geom
            w_tol = 1.00 if cbox is not None else 1.03
            h_tol = 1.00 if cbox is not None else 1.02
            if geom["width"] <= avail_w * w_tol and geom["height"] <= avail_h * h_tol:
                break

        t["chosen_px"] = chosen_px
        t["lines_spec"] = chosen_lines
        t["geom"] = chosen_geom

    # Step 2: Group Font-Size Harmonization (prevents `字号失衡` across sibling labels!)
    groups: dict[str, list[dict[str, Any]]] = {}
    for t in targets:
        gid = str(t.get("group_id") or f"{'box' if t.get('container_bbox') else 'free'}_{int(round(t['orig_font_px'] / 3.0))}")
        groups.setdefault(gid, []).append(t)

    for gid, members in groups.items():
        if len(members) < 2:
            continue
        min_chosen = min(m["chosen_px"] for m in members)
        max_chosen = max(m["chosen_px"] for m in members)
        # Keep sibling labels within a tight 1.15x visual band (or exact match if inside similarly sized boxes)
        cap_px = round(min_chosen * 1.15, 2)
        if max_chosen > cap_px:
            for m in members:
                if m["chosen_px"] > cap_px:
                    new_sz = max(m["min_allowed_px"], cap_px)
                    lines = wrap_label_lines(
                        m["composed"],
                        m["avail_w"],
                        measure_primary_fn=lambda s, _sz=new_sz: font_stack.measure_line(s, _sz)[0],
                        measure_secondary_fn=lambda s, _sz=new_sz: font_stack.measure_line(s, max(6.5, _sz * secondary_scale))[0],
                        max_lines_per_lang=3,
                    )
                    m["chosen_px"] = new_sz
                    m["lines_spec"] = lines
                    m["geom"] = font_stack.measure_block(lines, new_sz, secondary_scale, line_gap_ratio)

    # All semantic anchor points (for Voronoi indicator-relationship preservation)
    all_anchors: list[tuple[int, tuple[float, float]]] = []
    for idx, t in enumerate(targets):
        all_anchors.append((idx, tuple(t["anchor_xy"])))
    for f_idx, fb in enumerate(fixed_text_bboxes):
        all_anchors.append((-1 - f_idx, ((fb[0] + fb[2]) * 0.5, (fb[1] + fb[3]) * 0.5)))

    def _natural_top_left(t: dict[str, Any], bw: float, bh: float) -> tuple[float, float]:
        cbox = t.get("container_bbox")
        ax, ay = t["anchor_xy"]
        align = t.get("align", "center")
        if cbox is not None and not t.get("shared_container", False):
            # Center cleanly inside enclosing flowchart/card/circle container unless explicit left/right align given
            cx = (cbox[0] + cbox[2]) * 0.5
            cy = (cbox[1] + cbox[3]) * 0.5
            if t.get("explicit_align") and align in ("left", "start"):
                nx = max(cbox[0] + 8.0, min(t["orig_bbox"][0], cbox[2] - bw - 8.0))
            else:
                nx = cx - bw * 0.5
            ny = cy - bh * 0.5
            return nx, ny

        if align in ("left", "start"):
            nx = t["orig_bbox"][0]
        elif align in ("right", "end"):
            nx = t["orig_bbox"][2] - bw
        else:
            nx = ax - bw * 0.5
        ny = ay - bh * 0.5
        return nx, ny

    # Check if multiple targets share the exact same container_bbox (e.g. a multi-row legend frame)
    cbox_counts: dict[tuple[int, ...], list[dict[str, Any]]] = {}
    for t in targets:
        cb = t.get("container_bbox")
        if cb is not None:
            key = (int(round(cb[0] / 4)), int(round(cb[1] / 4)), int(round(cb[2] / 4)), int(round(cb[3] / 4)))
            cbox_counts.setdefault(key, []).append(t)
    for members in cbox_counts.values():
        if len(members) > 1:
            for m in members:
                m["shared_container"] = True

    def _generate_offsets(max_r: float, inside_container: bool) -> list[tuple[float, float]]:
        offsets: list[tuple[float, float]] = [(0.0, 0.0)]
        radii = [3, 6, 10, 15, 21, 28] if inside_container else [4, 8, 14, 22, 32, 44, 58, 74, 92, 114, 138, 166, 198]
        angles_deg = [0, 90, -90, 180, 25, -25, 155, -155, 50, -50, 130, -130, 72, -72, 108, -108]
        for r in radii:
            if r > max_r:
                break
            for ang in angles_deg:
                rad = math.radians(ang)
                offsets.append((round(r * math.cos(rad), 1), round(r * math.sin(rad), 1)))
        return offsets

    # Initial natural boxes
    placed_boxes: list[list[float]] = []
    for t in targets:
        bw, bh = t["geom"]["width"], t["geom"]["height"]
        nx, ny = _natural_top_left(t, bw, bh)
        placed_boxes.append([nx, ny, nx + bw, ny + bh])

    # Step 3: Multi-pass coordinate descent + adaptive micro step-down if extreme crowding occurs
    order_indices = sorted(
        range(len(targets)),
        key=lambda idx: (0 if targets[idx].get("container_bbox") is not None else 1, -(targets[idx]["geom"]["width"] * targets[idx]["geom"]["height"])),
    )

    for relax_round in range(4):
        any_overlap = False
        for idx in order_indices:
            t = targets[idx]
            bw, bh = t["geom"]["width"], t["geom"]["height"]
            nx, ny = _natural_top_left(t, bw, bh)
            cbox = t.get("container_bbox")
            inside_c = cbox is not None and not t.get("shared_container", False)
            dyn_r = 32.0 if inside_c else min(220.0, max(125.0, bw * 0.85, bh * 1.6))
            offsets = _generate_offsets(dyn_r, inside_c)
            own_anchor = tuple(t["anchor_xy"])
            edge_m = min(10.0, max(3.0, t["orig_bbox"][0], canvas_w - t["orig_bbox"][2]))

            best_score = 1e30
            best_box = [nx, ny, nx + bw, ny + bh]

            for dx, dy in offsets:
                x0 = nx + dx
                y0 = ny + dy
                cand = [x0, y0, x0 + bw, y0 + bh]

                # 1) Canvas bounds penalty (keep clean outer margin)
                oob_x = max(0.0, edge_m - cand[0]) + max(0.0, cand[2] - (canvas_w - edge_m))
                oob_y = max(0.0, 6.0 - cand[1]) + max(0.0, cand[3] - (canvas_h - 6.0))
                oob_pen = (oob_x + oob_y) * 2e6

                # Container boundary penalty if enclosed in a single-label container
                c_pen = 0.0
                if cbox is not None:
                    cpad_x = max(6.0, (cbox[2] - cbox[0]) * 0.05)
                    cpad_y = max(4.0, (cbox[3] - cbox[1]) * 0.05)
                    co_x = max(0.0, (cbox[0] + cpad_x) - cand[0]) + max(0.0, cand[2] - (cbox[2] - cpad_x))
                    co_y = max(0.0, (cbox[1] + cpad_y) - cand[1]) + max(0.0, cand[3] - (cbox[3] - cpad_y))
                    c_pen = (co_x + co_y) * 8e5

                # 2) Overlap with other placed target labels (strictly prioritized on round >= 1 or earlier placed)
                lbl_ov = 0.0
                for j, other in enumerate(placed_boxes):
                    if j == idx:
                        continue
                    if relax_round == 0 and order_indices.index(j) > order_indices.index(idx):
                        # Soft penalty against not-yet-moved natural box on pass 0
                        lbl_ov += bbox_overlap_area(cand, other, pad=pad_px * 0.5) * 2e5
                    else:
                        lbl_ov += bbox_overlap_area(cand, other, pad=pad_px) * 1e7

                # 3) Overlap with untouched fixed text labels
                fix_ov = 0.0
                for fb in fixed_text_bboxes:
                    fix_ov += bbox_overlap_area(cand, fb, pad=max(2.0, pad_px * 0.8)) * 1e7

                # 4) Graphic obstacle pixel collisions (strongly repel curves, arrows, and borders)
                obs_px = _obstacle_count(cand)
                obs_pen = obs_px * 35000.0

                # 5) Voronoi indicator ownership penalty (never drift closer to a neighbor's anchor than own anchor!)
                vor_pen = 0.0
                if cbox is None:
                    d_own = math.sqrt(bbox_point_dist_sq(cand, own_anchor))
                    for other_id, oa in all_anchors:
                        if other_id == idx:
                            continue
                        # Ignore anchors that were already virtually identical to own_anchor
                        if (oa[0] - own_anchor[0]) ** 2 + (oa[1] - own_anchor[1]) ** 2 < 36.0:
                            continue
                        d_other = math.sqrt(bbox_point_dist_sq(cand, oa))
                        if d_own > d_other - 3.0:
                            vor_pen += (d_own - d_other + 4.0) * 2.5e5

                # 6) Smooth displacement penalty
                disp_pen = math.hypot(dx, dy) * 12.0

                score = oob_pen + c_pen + lbl_ov + fix_ov + obs_pen + vor_pen + disp_pen
                if score < best_score:
                    best_score = score
                    best_box = cand
                    if score == 0.0:
                        break

            placed_boxes[idx] = best_box

        # Check if any pairwise label overlap remains
        overlapping_ids: set[int] = set()
        for i in range(len(placed_boxes)):
            for j in range(i + 1, len(placed_boxes)):
                if bbox_iou(placed_boxes[i], placed_boxes[j]) > 0.0:
                    any_overlap = True
                    overlapping_ids.add(i)
                    overlapping_ids.add(j)
            for fb in fixed_text_bboxes:
                if bbox_iou(placed_boxes[i], fb) > 0.0:
                    any_overlap = True
                    overlapping_ids.add(i)

        if not any_overlap and relax_round >= 1:
            break

        # If extreme crowding still leaves overlap, gently step down font size on colliding labels by 1px
        if any_overlap and relax_round < 3:
            for cid in overlapping_ids:
                ct = targets[cid]
                if ct["chosen_px"] > ct["min_allowed_px"]:
                    nsz = max(ct["min_allowed_px"], round(ct["chosen_px"] - 1.0, 2))
                    lines = wrap_label_lines(
                        ct["composed"],
                        ct["avail_w"],
                        measure_primary_fn=lambda s, _sz=nsz: font_stack.measure_line(s, _sz)[0],
                        measure_secondary_fn=lambda s, _sz=nsz: font_stack.measure_line(s, max(6.5, _sz * secondary_scale))[0],
                        max_lines_per_lang=3,
                    )
                    ct["chosen_px"] = nsz
                    ct["lines_spec"] = lines
                    ct["geom"] = font_stack.measure_block(lines, nsz, secondary_scale, line_gap_ratio)

    for idx, t in enumerate(targets):
        t["placed_bbox"] = [round(v, 2) for v in placed_boxes[idx]]
        t["obstacle_overlap_px"] = _obstacle_count(placed_boxes[idx])
    return targets


# ---------------------------------------------------------------------------
# SVG Vector Surgical Pipeline
# ---------------------------------------------------------------------------

def _svg_local_tag(elem: Any) -> str:
    tag = getattr(elem, "tag", "")
    if not isinstance(tag, str):
        return ""
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _parse_svg_length(val: str | None, default: float) -> float:
    if not val:
        return default
    m = re.match(r"\s*([+-]?(?:\d+\.?\d*|\.\d+))", str(val))
    return float(m.group(1)) if m else default


def _parse_style_dict(style_str: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    if not style_str:
        return out
    for part in style_str.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip().lower()] = v.strip()
    return out


def _format_style_dict(d: dict[str, str]) -> str:
    return "; ".join(f"{k}: {v}" for k, v in d.items() if v)


def _get_svg_canvas_size(root: Any) -> tuple[float, float, float, float]:
    vb = root.get("viewBox")
    if vb:
        nums = [float(x) for x in re.findall(r"[+-]?(?:\d+\.?\d*|\.\d+)", vb)]
        if len(nums) == 4 and nums[2] > 0 and nums[3] > 0:
            return nums[0], nums[1], nums[2], nums[3]
    w = _parse_svg_length(root.get("width"), 800.0)
    h = _parse_svg_length(root.get("height"), 600.0)
    return 0.0, 0.0, w, h


def _canonical_non_text_svg_bytes(root: Any) -> bytes:
    clone = copy.deepcopy(root)
    for elem in list(clone.iter()):
        if _svg_local_tag(elem) == "text":
            parent = elem.getparent()
            if parent is not None:
                parent.remove(elem)
    return etree.tostring(clone, encoding="utf-8")


def _save_rgb_deliverable(rgb_arr: np.ndarray, out_path: Path) -> np.ndarray:
    """Save RGB image in exact format matching `out_path` extension and return decoded verification array."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    pil_img = Image.fromarray(rgb_arr)
    ext = out_path.suffix.lower()
    if ext == ".pdf":
        pil_img.save(str(out_path), format="PDF", resolution=144.0)
        return rgb_arr
    if ext in (".jpg", ".jpeg"):
        pil_img.save(str(out_path), format="JPEG", quality=98, subsampling=0)
    elif ext == ".webp":
        pil_img.save(str(out_path), format="WEBP", lossless=True)
    else:
        pil_img.save(str(out_path), format="PNG")
    try:
        return np.array(Image.open(str(out_path)).convert("RGB"))
    except Exception:
        return rgb_arr


def _rasterize_svg_bytes(svg_bytes: bytes, target_w: int, target_h: int) -> np.ndarray:
    # Tier 1: PyMuPDF SVG rasterizer
    try:
        doc = fitz.open(stream=svg_bytes, filetype="svg")
        page = doc[0]
        rect = page.rect
        zx = target_w / max(1.0, rect.width)
        zy = target_h / max(1.0, rect.height)
        pix = page.get_pixmap(matrix=fitz.Matrix(zx, zy), alpha=False)
        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3).copy()
        doc.close()
        if arr.shape[1] != target_w or arr.shape[0] != target_h:
            arr = np.array(Image.fromarray(arr).resize((target_w, target_h), Image.Resampling.BILINEAR))
        return arr
    except Exception:
        pass

    # Tier 2: cairosvg if installed
    try:
        import io
        import cairosvg  # type: ignore
        png_data = cairosvg.svg2png(bytestring=svg_bytes, output_width=target_w, output_height=target_h)
        return np.array(Image.open(io.BytesIO(png_data)).convert("RGB"))
    except Exception:
        pass

    # Tier 3: Pure PIL geometric vector fallback (never crashes even without external SVG libraries)
    from PIL import ImageDraw
    canvas = Image.new("RGB", (target_w, target_h), (255, 255, 255))
    draw = ImageDraw.Draw(canvas)
    try:
        r = etree.fromstring(svg_bytes)
        vb_x, vb_y, vb_w, vb_h = _get_svg_canvas_size(r)
        sx = target_w / max(1.0, vb_w)
        sy = target_h / max(1.0, vb_h)
        for el in r.iter():
            tg = _svg_local_tag(el)
            if tg == "rect":
                x = (_parse_svg_length(el.get("x"), 0.0) - vb_x) * sx
                y = (_parse_svg_length(el.get("y"), 0.0) - vb_y) * sy
                w = _parse_svg_length(el.get("width"), 0.0) * sx
                h = _parse_svg_length(el.get("height"), 0.0) * sy
                fc = el.get("fill")
                sc = el.get("stroke")
                fill_rgb = parse_css_color(fc, (255, 255, 255, 255))[:3] if fc and fc != "none" else None
                strk_rgb = parse_css_color(sc, (40, 40, 40, 255))[:3] if sc and sc != "none" else None
                if w > 0 and h > 0:
                    draw.rectangle([x, y, x + w, y + h], fill=fill_rgb, outline=strk_rgb)
            elif tg == "line":
                x1 = (_parse_svg_length(el.get("x1"), 0.0) - vb_x) * sx
                y1 = (_parse_svg_length(el.get("y1"), 0.0) - vb_y) * sy
                x2 = (_parse_svg_length(el.get("x2"), 0.0) - vb_x) * sx
                y2 = (_parse_svg_length(el.get("y2"), 0.0) - vb_y) * sy
                sc = parse_css_color(el.get("stroke"), (40, 40, 40, 255))[:3]
                draw.line([(x1, y1), (x2, y2)], fill=sc, width=2)
    except Exception:
        pass
    return np.array(canvas)


def process_svg_figure(
    svg_path: Path,
    label_entries: list[dict[str, Any]],
    glossary: list[dict[str, Any]],
    lang_cfg: dict[str, Any],
    font_stack: FontStack,
    output_svg_path: Path | None,
    output_png_path: Path | None,
    typography_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Surgically update target `<text>` nodes in an SVG while preserving 100% of non-text vector primitives."""
    parser = etree.XMLParser(remove_blank_text=False, recover=True)
    tree = etree.parse(str(svg_path), parser)
    root = tree.getroot()
    vb_x, vb_y, vb_w, vb_h = _get_svg_canvas_size(root)
    before_non_text_ast = _canonical_non_text_svg_bytes(root)

    # Walk tree collecting cumulative transforms, <rect> containers, and <text> elements
    rect_boxes: list[list[float]] = []
    text_nodes: list[dict[str, Any]] = []

    _NON_RENDERED_SVG_TAGS = {"defs", "clipPath", "mask", "symbol", "pattern", "marker", "style", "metadata", "title", "desc"}

    def _walk(node: Any, ctm: tuple[float, ...], inherited_style: dict[str, str]) -> None:
        tag = _svg_local_tag(node)
        if tag in _NON_RENDERED_SVG_TAGS:
            return
        local_t = parse_svg_transform(node.get("transform"))
        cur_ctm = _mat_mul(ctm, local_t)
        cur_style = dict(inherited_style)
        for attr in ("font-size", "text-anchor", "fill", "font-family", "font-weight", "display", "visibility"):
            if node.get(attr):
                cur_style[attr] = str(node.get(attr)).strip()
        cur_style.update(_parse_style_dict(node.get("style")))
        if cur_style.get("display", "").lower() == "none" or cur_style.get("visibility", "").lower() == "hidden":
            return

        if tag == "rect":
            rx = _parse_svg_length(node.get("x"), 0.0)
            ry = _parse_svg_length(node.get("y"), 0.0)
            rw = _parse_svg_length(node.get("width"), 0.0)
            rh = _parse_svg_length(node.get("height"), 0.0)
            if rw > 12 and rh > 10:
                corners = [
                    _mat_apply(cur_ctm, rx - vb_x, ry - vb_y),
                    _mat_apply(cur_ctm, rx + rw - vb_x, ry - vb_y),
                    _mat_apply(cur_ctm, rx - vb_x, ry + rh - vb_y),
                    _mat_apply(cur_ctm, rx + rw - vb_x, ry + rh - vb_y),
                ]
                bx0 = min(p[0] for p in corners)
                bx1 = max(p[0] for p in corners)
                by0 = min(p[1] for p in corners)
                by1 = max(p[1] for p in corners)
                if (bx1 - bx0) * (by1 - by0) < 0.35 * (vb_w * vb_h):
                    rect_boxes.append([bx0, by0, bx1, by1])
        elif tag == "text":
            fs_local = _parse_svg_length(cur_style.get("font-size"), 14.0)
            tspan_xs: list[float] = []
            tspan_ys: list[float] = []
            lines_acc: list[str] = []
            cur_line_buf = (node.text or "").strip("\r\n")
            prev_y = _parse_svg_length(node.get("y"), 0.0) if node.get("y") is not None else None

            for ch in node:
                if _svg_local_tag(ch) == "tspan":
                    ct = "".join(ch.itertext()).strip("\r\n")
                    if ch.get("x") is not None:
                        tspan_xs.append(_parse_svg_length(ch.get("x"), 0.0))
                    ch_y = _parse_svg_length(ch.get("y"), 0.0) if ch.get("y") is not None else None
                    if ch_y is not None:
                        tspan_ys.append(ch_y)
                    dy_attr = ch.get("dy")
                    dy_val = _parse_svg_length(dy_attr, 0.0) if dy_attr is not None else 0.0
                    is_newline = False
                    if cur_line_buf.strip():
                        if abs(dy_val) >= fs_local * 0.55:
                            is_newline = True
                        elif ch_y is not None and prev_y is not None and abs(ch_y - prev_y) >= fs_local * 0.55:
                            is_newline = True
                    if ch_y is not None:
                        prev_y = ch_y
                    if is_newline:
                        lines_acc.append(cur_line_buf.strip())
                        cur_line_buf = ct
                    else:
                        cur_line_buf += ct
                if ch.tail:
                    cur_line_buf += ch.tail.strip("\r\n")
            if cur_line_buf.strip():
                lines_acc.append(cur_line_buf.strip())
            full_txt = "\n".join(lines_acc) if lines_acc else "".join(node.itertext()).strip()
            lx = _parse_svg_length(node.get("x"), tspan_xs[0] if tspan_xs else 0.0)
            ly = _parse_svg_length(node.get("y"), tspan_ys[0] if tspan_ys else 0.0)
            gx, gy = _mat_apply(cur_ctm, lx - vb_x, ly - vb_y)
            scale_factor = math.hypot(cur_ctm[0], cur_ctm[1]) or 1.0
            fs_local = _parse_svg_length(cur_style.get("font-size"), 14.0)
            fs_global = max(6.5, fs_local * scale_factor)
            anchor_attr = cur_style.get("text-anchor", "start").strip().lower()
            align = "center" if anchor_attr == "middle" else ("right" if anchor_attr == "end" else "left")

            lines_init = [{"text": ln, "role": "primary"} for ln in (full_txt.splitlines() or [full_txt])]
            geom = font_stack.measure_block(lines_init, fs_global)
            bw, bh = max(8.0, geom["width"]), max(fs_global, geom["height"])
            asc = geom["lines"][0]["ascent"] if geom["lines"] else fs_global * 0.8
            if align == "center":
                x0 = gx - bw * 0.5
            elif align == "right":
                x0 = gx - bw
            else:
                x0 = gx
            y0 = gy - asc
            bbox = [x0, y0, x0 + bw, y0 + bh]
            text_nodes.append({
                "elem": node,
                "svg_id": node.get("id") or "",
                "text": full_txt,
                "ctm": cur_ctm,
                "scale_factor": scale_factor,
                "font_px": fs_global,
                "align": align,
                "text_anchor": anchor_attr,
                "fill": cur_style.get("fill", "#14181F"),
                "style_dict": _parse_style_dict(node.get("style")),
                "bbox": bbox,
                "center": ((bbox[0] + bbox[2]) * 0.5, (bbox[1] + bbox[3]) * 0.5),
            })
            return

        for child in node:
            if isinstance(getattr(child, "tag", None), str):
                _walk(child, cur_ctm, cur_style)

    _walk(root, (1.0, 0.0, 0.0, 1.0, 0.0, 0.0), {})

    # If label_entries omitted explicit targets but glossary exists, auto-match all SVG <text> nodes in glossary
    if not label_entries and glossary:
        for idx, tn in enumerate(text_nodes, start=1):
            norm_t = " ".join(tn["text"].split()).lower()
            for g in glossary:
                g_keys = [g.get("original_text"), g.get("source"), g.get("wrong_text"), g.get("en"), g.get("zh")]
                if any(isinstance(k, str) and " ".join(k.split()).lower() == norm_t for k in g_keys if k):
                    label_entries.append({"id": tn["svg_id"] or f"L{idx:02d}", "original_text": tn["text"]})
                    break

    # Match each label_entry to its corresponding SVG <text> element
    used_node_indices: set[int] = set()
    targets: list[dict[str, Any]] = []
    unmatched_items: list[dict[str, Any]] = []
    requested_count = len(label_entries)
    max_pos_dist = max(80.0, min(vb_w, vb_h) * 0.16)

    for e_idx, entry in enumerate(label_entries, start=1):
        composed = compose_expected_label_text(entry, glossary, lang_cfg)
        want_id = str(entry.get("svg_id") or entry.get("element_id") or entry.get("id") or "").strip()
        want_orig = composed["original_text"]
        hint_bbox = normalize_input_bbox(entry.get("bbox") or entry.get("region"), vb_w, vb_h)
        hint_pt: tuple[float, float] | None = None
        raw_pos = entry.get("position") or entry.get("anchor") or entry.get("xy")
        if isinstance(raw_pos, (list, tuple)) and len(raw_pos) == 2:
            hint_pt = (float(raw_pos[0]) - vb_x, float(raw_pos[1]) - vb_y)
        elif isinstance(raw_pos, dict) and "x" in raw_pos and "y" in raw_pos:
            hint_pt = (float(raw_pos["x"]) - vb_x, float(raw_pos["y"]) - vb_y)
        elif hint_bbox:
            hint_pt = ((hint_bbox[0] + hint_bbox[2]) * 0.5, (hint_bbox[1] + hint_bbox[3]) * 0.5)

        best_ni: int | None = None
        best_match_score = -1e9
        norm_want = " ".join(want_orig.split()).lower()

        for ni, tn in enumerate(text_nodes):
            if ni in used_node_indices:
                continue
            norm_tn = " ".join(tn["text"].split()).lower()
            if not norm_tn and not (want_id and tn["svg_id"] == want_id):
                continue
            sc = 0.0
            if want_id and tn["svg_id"] and tn["svg_id"] == want_id:
                sc += 10000.0
            if want_orig and tn["text"].strip() == want_orig.strip():
                sc += 5000.0
            elif norm_want and norm_tn == norm_want:
                sc += 4000.0
            elif norm_want and norm_tn and len(norm_tn) >= 2 and (norm_want in norm_tn or norm_tn in norm_want):
                sc += 1500.0
            if hint_pt is not None:
                dist = math.hypot(tn["center"][0] - hint_pt[0], tn["center"][1] - hint_pt[1])
                if dist <= max_pos_dist:
                    sc += max(0.0, 1200.0 - dist * 8.0)
            if sc > best_match_score and sc >= 400.0:
                best_match_score = sc
                best_ni = ni

        if best_ni is None:
            unmatched_items.append({
                "label_id": want_id or f"L{e_idx:02d}",
                "original_text": want_orig,
                "expected_text": composed["expected_text"],
                "reason": "unmatched_in_svg",
            })
            continue
        used_node_indices.add(best_ni)
        tn = text_nodes[best_ni]

        # Detect smallest enclosing container <rect>
        cx, cy = tn["center"]
        enclosing: list[float] | None = None
        enclosing_area = 1e18
        for rb in rect_boxes:
            if rb[0] - 2.0 <= cx <= rb[2] + 2.0 and rb[1] - 2.0 <= cy <= rb[3] + 2.0:
                area = (rb[2] - rb[0]) * (rb[3] - rb[1])
                if area < enclosing_area and (rb[2] - rb[0]) >= 28.0 and (rb[3] - rb[1]) >= 16.0:
                    enclosing = rb
                    enclosing_area = area

        anchor_x = tn["bbox"][0] if tn["align"] == "left" else (tn["bbox"][2] if tn["align"] == "right" else cx)
        targets.append({
            "label_id": str(entry.get("id") or tn["svg_id"] or f"L{e_idx:02d}"),
            "node_index": best_ni,
            "composed": composed,
            "orig_bbox": tn["bbox"],
            "anchor_xy": (anchor_x, cy),
            "align": str(entry.get("align") or tn["align"]),
            "explicit_align": bool(entry.get("align")),
            "orig_font_px": float(entry.get("font_size") or tn["font_px"]),
            "fill_css": str(entry.get("color") or tn["fill"] or "#14181F"),
            "container_bbox": enclosing,
            "free_span_bbox": None,
            "group_id": entry.get("group"),
        })

    fixed_text_bboxes = [
        tn["bbox"] for ni, tn in enumerate(text_nodes)
        if ni not in used_node_indices and tn["text"].strip()
    ]

    # Build non-text graphic obstacle mask from text-stripped SVG render
    raster_w = max(400, min(1800, int(round(vb_w))))
    raster_h = max(300, min(1800, int(round(vb_h))))
    before_full_rgb = _rasterize_svg_bytes(etree.tostring(root, encoding="utf-8"), raster_w, raster_h)
    no_text_rgb = _rasterize_svg_bytes(before_non_text_ast, raster_w, raster_h)

    # Global background color = median of outer border pixels
    border_pixels = np.concatenate([
        no_text_rgb[0, :, :], no_text_rgb[-1, :, :],
        no_text_rgb[:, 0, :], no_text_rgb[:, -1, :],
    ], axis=0)
    global_bg = np.median(border_pixels, axis=0)
    obstacle_mask = np.max(np.abs(no_text_rgb.astype(np.int16) - global_bg.astype(np.int16)), axis=2) > 22

    # Carve out uniform interior fill of enclosing container rects while keeping their border strokes as obstacles
    sx_m = raster_w / max(1.0, vb_w)
    sy_m = raster_h / max(1.0, vb_h)
    for t in targets:
        cb = t.get("container_bbox")
        if cb is not None:
            x0i = max(0, min(raster_w - 1, int(round((cb[0] + 3.0) * sx_m))))
            y0i = max(0, min(raster_h - 1, int(round((cb[1] + 3.0) * sy_m))))
            x1i = max(x0i + 1, min(raster_w, int(round((cb[2] - 3.0) * sx_m))))
            y1i = max(y0i + 1, min(raster_h, int(round((cb[3] - 3.0) * sy_m))))
            patch = no_text_rgb[y0i:y1i, x0i:x1i]
            if patch.size >= 12:
                med_fill = np.median(patch.reshape(-1, 3), axis=0)
                obstacle_mask[y0i:y1i, x0i:x1i] = (
                    np.max(np.abs(patch.astype(np.int16) - med_fill.astype(np.int16)), axis=2) > 25
                )

    solve_global_layout(vb_w, vb_h, targets, fixed_text_bboxes, obstacle_mask, font_stack, typography_cfg)

    # Apply surgical XML updates ONLY to matched <text> elements
    css_font_stack = font_stack.svg_font_family_css()

    for t in targets:
        tn = text_nodes[t["node_index"]]
        elem = tn["elem"]
        elem_tag_str = str(elem.tag)
        tspan_tag = f"{elem_tag_str.rsplit('}', 1)[0]}}}tspan" if "}" in elem_tag_str else "tspan"
        inv_ctm = _mat_inv(tn["ctm"])
        scale_f = tn["scale_factor"] or 1.0
        placed = t["placed_bbox"]
        geom = t["geom"]
        align = t["align"]

        if align in ("left", "start"):
            svg_anchor = "start"
            gx_anchor = placed[0]
        elif align in ("right", "end"):
            svg_anchor = "end"
            gx_anchor = placed[2]
        else:
            svg_anchor = "middle"
            gx_anchor = (placed[0] + placed[2]) * 0.5

        first_base_gy = placed[1] + (geom["lines"][0]["y_baseline"] if geom["lines"] else t["chosen_px"] * 0.8)
        lx0, ly0 = _mat_apply(inv_ctm, gx_anchor, first_base_gy)
        lx0 += vb_x
        ly0 += vb_y

        # Clear old text and child tspans cleanly
        elem.text = None
        for child in list(elem):
            elem.remove(child)

        local_primary_fs = round(t["chosen_px"] / scale_f, 2)
        elem.set("x", f"{lx0:.2f}")
        elem.set("y", f"{ly0:.2f}")
        elem.set("text-anchor", svg_anchor)
        elem.set("font-size", f"{local_primary_fs:.2f}")
        elem.set("font-family", css_font_stack)
        elem.set("fill", t["fill_css"])

        st = dict(tn["style_dict"])
        if st:
            st["font-size"] = f"{local_primary_fs:.2f}px"
            st["text-anchor"] = svg_anchor
            st["font-family"] = css_font_stack
            st["fill"] = t["fill_css"]
            elem.set("style", _format_style_dict(st))

        for l_idx, ln_info in enumerate(geom["lines"]):
            gy_line = placed[1] + ln_info["y_baseline"]
            lx_i, ly_i = _mat_apply(inv_ctm, gx_anchor, gy_line)
            lx_i += vb_x
            ly_i += vb_y
            ts = etree.SubElement(elem, tspan_tag)
            ts.set("x", f"{lx_i:.2f}")
            ts.set("y", f"{ly_i:.2f}")
            ts.set("font-size", f"{round(ln_info['font_px'] / scale_f, 2):.2f}")
            ts.text = ln_info["text"]

    after_non_text_ast = _canonical_non_text_svg_bytes(root)
    non_text_ast_identical = (before_non_text_ast == after_non_text_ast)

    out_svg_bytes = etree.tostring(tree, encoding="utf-8", xml_declaration=True)
    if output_svg_path is not None:
        output_svg_path.parent.mkdir(parents=True, exist_ok=True)
        output_svg_path.write_bytes(out_svg_bytes)

    after_full_rgb = _rasterize_svg_bytes(out_svg_bytes, raster_w, raster_h)
    if output_png_path is not None:
        after_full_rgb = _save_rgb_deliverable(after_full_rgb, output_png_path)

    # Masked pixel invariance verification outside union of old + new label bboxes
    edit_mask = np.zeros((raster_h, raster_w), dtype=bool)
    for t in targets:
        for bb in (t["orig_bbox"], t["placed_bbox"]):
            x0i = max(0, int(math.floor((bb[0] - 6.0) * sx_m)))
            y0i = max(0, int(math.floor((bb[1] - 6.0) * sy_m)))
            x1i = min(raster_w, int(math.ceil((bb[2] + 6.0) * sx_m)))
            y1i = min(raster_h, int(math.ceil((bb[3] + 6.0) * sy_m)))
            edit_mask[y0i:y1i, x0i:x1i] = True

    outside = ~edit_mask
    if int(outside.sum()) > 0:
        diff_outside = np.max(np.abs(before_full_rgb.astype(np.int16) - after_full_rgb.astype(np.int16)), axis=2) > 3
        unchanged_ratio = float(1.0 - (diff_outside & outside).sum() / outside.sum())
    else:
        unchanged_ratio = 1.0

    return build_verification_bundle(
        targets=targets,
        fixed_text_bboxes=fixed_text_bboxes,
        lang_cfg=lang_cfg,
        source_format="svg",
        canvas_size=(vb_w, vb_h),
        non_text_ast_identical=non_text_ast_identical,
        outside_mask_unchanged_ratio=unchanged_ratio,
        requested_count=requested_count,
        unmatched_items=unmatched_items,
    )


# ---------------------------------------------------------------------------
# Raster (PNG / JPG / WEBP) & PDF Surgical Pipeline
# ---------------------------------------------------------------------------

def _connected_components_8(binary_mask: np.ndarray) -> tuple[np.ndarray, int]:
    """Fast pure-numpy/deque 8-connected component labeling on compact ROI masks."""
    h, w = binary_mask.shape
    labels = np.zeros((h, w), dtype=np.int32)
    comp_id = 0
    ys, xs = np.where(binary_mask)
    for sy, sx in zip(ys.tolist(), xs.tolist()):
        if labels[sy, sx] != 0:
            continue
        comp_id += 1
        labels[sy, sx] = comp_id
        q = deque([(sy, sx)])
        while q:
            cy, cx = q.popleft()
            y0 = max(0, cy - 1)
            y1 = min(h, cy + 2)
            x0 = max(0, cx - 1)
            x1 = min(w, cx + 2)
            for ny in range(y0, y1):
                for nx in range(x0, x1):
                    if binary_mask[ny, nx] and labels[ny, nx] == 0:
                        labels[ny, nx] = comp_id
                        q.append((ny, nx))
    return labels, comp_id


def _dilate_bool(mask: np.ndarray, radius: int = 2) -> np.ndarray:
    out = mask.copy()
    for _ in range(radius):
        p = np.pad(out, 1, mode="constant", constant_values=False)
        out = (
            p[:-2, :-2] | p[:-2, 1:-1] | p[:-2, 2:]
            | p[1:-1, :-2] | p[1:-1, 1:-1] | p[1:-1, 2:]
            | p[2:, :-2] | p[2:, 1:-1] | p[2:, 2:]
        )
    return out


def _inpaint_glyph_patch(roi_rgb: np.ndarray, erase_mask: np.ndarray, fallback_bg: np.ndarray) -> np.ndarray:
    """Smooth harmonic diffusion background reconstruction inside `erase_mask` (preserves shaded/colored fills)."""
    out = roi_rgb.astype(np.float32).copy()
    if not erase_mask.any():
        return roi_rgb.copy()
    clean_pixels = roi_rgb[~erase_mask]
    init_bg = np.median(clean_pixels, axis=0) if len(clean_pixels) >= 6 else fallback_bg.astype(np.float32)
    out[erase_mask] = init_bg
    # 14 iterations of Jacobi boundary-clamped Laplace smoothing eliminates seam gradients cleanly
    for _ in range(14):
        p = np.pad(out, ((1, 1), (1, 1), (0, 0)), mode="edge")
        avg = 0.25 * (p[:-2, 1:-1] + p[2:, 1:-1] + p[1:-1, :-2] + p[1:-1, 2:])
        out[erase_mask] = avg[erase_mask]
    return np.clip(np.round(out), 0, 255).astype(np.uint8)


def _discover_free_span_or_container(
    clean_rgb: np.ndarray,
    seed_bbox: list[float],
    bg_rgb: np.ndarray,
) -> tuple[list[float] | None, list[float]]:
    """Ray-cast outward across uniform `bg_rgb` pixels to discover enclosing container walls or free span."""
    h, w = clean_rgb.shape[:2]
    cx = int(round((seed_bbox[0] + seed_bbox[2]) * 0.5))
    cy = int(round((seed_bbox[1] + seed_bbox[3]) * 0.5))
    cx = max(1, min(w - 2, cx))
    cy = max(1, min(h - 2, cy))

    band_y0 = max(0, int(round(seed_bbox[1])))
    band_y1 = min(h, max(band_y0 + 2, int(round(seed_bbox[3]))))
    band_x0 = max(0, int(round(seed_bbox[0])))
    band_x1 = min(w, max(band_x0 + 2, int(round(seed_bbox[2]))))

    tol = 22
    # Scan left & right
    lx = band_x0
    hit_left_wall = False
    while lx > 1:
        col = clean_rgb[band_y0:band_y1, lx - 1]
        if float(np.percentile(np.max(np.abs(col.astype(np.int16) - bg_rgb.astype(np.int16)), axis=1), 85)) > tol:
            hit_left_wall = True
            break
        lx -= 1

    rx = band_x1
    hit_right_wall = False
    while rx < w - 1:
        col = clean_rgb[band_y0:band_y1, rx]
        if float(np.percentile(np.max(np.abs(col.astype(np.int16) - bg_rgb.astype(np.int16)), axis=1), 85)) > tol:
            hit_right_wall = True
            break
        rx += 1

    # Scan up & down across center narrow strip
    sx0 = max(0, cx - max(6, (band_x1 - band_x0) // 4))
    sx1 = min(w, cx + max(6, (band_x1 - band_x0) // 4) + 1)
    ty = band_y0
    hit_top_wall = False
    while ty > 1:
        row = clean_rgb[ty - 1, sx0:sx1]
        if float(np.percentile(np.max(np.abs(row.astype(np.int16) - bg_rgb.astype(np.int16)), axis=1), 85)) > tol:
            hit_top_wall = True
            break
        ty -= 1

    by = band_y1
    hit_bot_wall = False
    while by < h - 1:
        row = clean_rgb[by, sx0:sx1]
        if float(np.percentile(np.max(np.abs(row.astype(np.int16) - bg_rgb.astype(np.int16)), axis=1), 85)) > tol:
            hit_bot_wall = True
            break
        by += 1

    free_span = [float(lx), float(ty), float(rx), float(by)]
    box_w = float(rx - lx)
    box_h = float(by - ty)
    # Closed container box if all 4 walls hit crisp borders and box area is < 30% of canvas
    if (
        hit_left_wall and hit_right_wall and hit_top_wall and hit_bot_wall
        and 36.0 <= box_w <= w * 0.65
        and 18.0 <= box_h <= h * 0.65
        and (box_w * box_h) < 0.40 * (w * h)
    ):
        return free_span, free_span
    return None, free_span


def process_raster_or_pdf_figure(
    input_path: Path,
    label_entries: list[dict[str, Any]],
    glossary: list[dict[str, Any]],
    lang_cfg: dict[str, Any],
    font_stack: FontStack,
    output_path: Path,
    typography_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Surgically erase target text glyphs on Raster/PDF figures, solve anti-collision layout, and render crisp text."""
    ext = input_path.suffix.lower()
    pdf_spans: list[dict[str, Any]] = []
    pdf_scale = 1.0

    if ext == ".pdf":
        doc = fitz.open(str(input_path))
        page = doc[0]
        pdf_scale = 2.0  # ~144 DPI coordinate precision, crisp rendering
        for blk in page.get_text("dict").get("blocks", []):
            for ln in blk.get("lines", []):
                ltxt = "".join(sp.get("text", "") for sp in ln.get("spans", [])).strip()
                if not ltxt:
                    continue
                lb = ln.get("bbox", [0, 0, 0, 0])
                fs = max((float(sp.get("size", 12.0)) for sp in ln.get("spans", [])), default=12.0)
                col_int = ln.get("spans", [{}])[0].get("color", 0)
                r = (col_int >> 16) & 255
                g = (col_int >> 8) & 255
                b = col_int & 255
                pdf_spans.append({
                    "text": ltxt,
                    "bbox": [lb[0] * pdf_scale, lb[1] * pdf_scale, lb[2] * pdf_scale, lb[3] * pdf_scale],
                    "font_px": fs * pdf_scale,
                    "rgb": (r, g, b),
                })
        pix = page.get_pixmap(matrix=fitz.Matrix(pdf_scale, pdf_scale), alpha=False)
        orig_rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3).copy()
        doc.close()
        source_format = "pdf"
    else:
        pil_in = Image.open(str(input_path)).convert("RGB")
        orig_rgb = np.array(pil_in)
        source_format = ext.lstrip(".") or "png"

    h, w = orig_rgb.shape[:2]
    clean_rgb = orig_rgb.copy()
    erased_union_mask = np.zeros((h, w), dtype=bool)
    protected_strokes_mask = np.zeros((h, w), dtype=bool)

    # Auto-populate PDF targets from glossary if label_entries omitted explicit targets
    if not label_entries and glossary and pdf_spans:
        for idx, sp in enumerate(pdf_spans, start=1):
            norm_s = " ".join(sp["text"].split()).lower()
            for g in glossary:
                g_keys = [g.get("original_text"), g.get("source"), g.get("wrong_text"), g.get("en"), g.get("zh")]
                if any(isinstance(k, str) and " ".join(k.split()).lower() == norm_s for k in g_keys if k):
                    label_entries.append({"id": f"P{idx:02d}", "original_text": sp["text"], "bbox": list(sp["bbox"])})
                    break

    used_pdf_spans: set[int] = set()
    targets: list[dict[str, Any]] = []
    unmatched_items: list[dict[str, Any]] = []
    requested_count = len(label_entries)

    for e_idx, entry in enumerate(label_entries, start=1):
        composed = compose_expected_label_text(entry, glossary, lang_cfg)
        raw_bb = entry.get("bbox") or entry.get("region")
        if raw_bb is not None and ext == ".pdf" and entry.get("bbox_unit") == "pt":
            if isinstance(raw_bb, (list, tuple)) and len(raw_bb) == 4:
                raw_bb = [float(v) * pdf_scale for v in raw_bb]
        bb = normalize_input_bbox(raw_bb, float(w), float(h))

        matched_pdf: dict[str, Any] | None = None
        if bb is not None and pdf_spans:
            for si, sp in enumerate(pdf_spans):
                if si not in used_pdf_spans and bbox_iou(bb, sp["bbox"]) > 0.25:
                    used_pdf_spans.add(si)
                    matched_pdf = sp
                    break
        elif bb is None and pdf_spans:
            norm_w = " ".join(composed["original_text"].split()).lower()
            for si, sp in enumerate(pdf_spans):
                if si in used_pdf_spans:
                    continue
                if norm_w and " ".join(sp["text"].split()).lower() == norm_w:
                    used_pdf_spans.add(si)
                    matched_pdf = sp
                    bb = list(sp["bbox"])
                    break

        if bb is None:
            raw_pos = entry.get("position") or entry.get("anchor") or entry.get("xy")
            if isinstance(raw_pos, (list, tuple)) and len(raw_pos) == 2:
                px, py = float(raw_pos[0]), float(raw_pos[1])
                if 0.0 <= px <= 1.0 and 0.0 <= py <= 1.0 and w > 10:
                    px, py = px * w, py * h
                est_w = max(44.0, len(composed["original_text"]) * 11.0)
                bb = normalize_input_bbox([px - est_w * 0.5, py - 16.0, px + est_w * 0.5, py + 16.0], float(w), float(h))

        if bb is None:
            unmatched_items.append({
                "label_id": str(entry.get("id") or f"L{e_idx:02d}"),
                "original_text": composed["original_text"],
                "expected_text": composed["expected_text"],
                "reason": "missing_bbox_or_position_on_raster",
            })
            continue

        # Expand ROI slightly by 3px to sample clean perimeter background, while protecting border-crossing lines!
        pad_roi = 3
        rx0 = max(0, int(math.floor(bb[0])) - pad_roi)
        ry0 = max(0, int(math.floor(bb[1])) - pad_roi)
        rx1 = min(w, int(math.ceil(bb[2])) + pad_roi)
        ry1 = min(h, int(math.ceil(bb[3])) + pad_roi)
        roi = clean_rgb[ry0:ry1, rx0:rx1]
        rh, rw = roi.shape[:2]
        if rh < 2 or rw < 2:
            unmatched_items.append({
                "label_id": str(entry.get("id") or f"L{e_idx:02d}"),
                "original_text": composed["original_text"],
                "expected_text": composed["expected_text"],
                "reason": "degenerate_out_of_bounds_roi",
            })
            continue

        # Estimate local background color from perimeter ring (25th-75th brightness mode -> median)
        perim = np.concatenate([roi[0, :], roi[-1, :], roi[:, 0], roi[:, -1]], axis=0)
        bg_rgb = np.median(perim, axis=0)
        fg_diff = np.max(np.abs(roi.astype(np.int16) - bg_rgb.astype(np.int16)), axis=2)
        fg_mask = fg_diff > 26

        comp_map, n_comp = _connected_components_8(fg_mask)
        glyph_mask = np.zeros((rh, rw), dtype=bool)
        stroke_protect = np.zeros((rh, rw), dtype=bool)

        ix0 = max(0, int(math.floor(bb[0])) - rx0)
        iy0 = max(0, int(math.floor(bb[1])) - ry0)
        ix1 = min(rw, int(math.ceil(bb[2])) - rx0)
        iy1 = min(rh, int(math.ceil(bb[3])) - ry0)

        for cid in range(1, n_comp + 1):
            cm = (comp_map == cid)
            ys_c, xs_c = np.where(cm)
            cy0, cy1 = int(ys_c.min()), int(ys_c.max()) + 1
            cx0, cx1 = int(xs_c.min()), int(xs_c.max()) + 1
            cw_c, ch_c = cx1 - cx0, cy1 - cy0
            touches_opp_x = (cx0 == 0 and cx1 == rw)
            touches_opp_y = (cy0 == 0 and cy1 == rh)
            # Protect continuous structural lines/box borders crossing right across the ROI!
            if (touches_opp_x and ch_c <= max(5, rh // 4)) or (touches_opp_y and cw_c <= max(5, rw // 4)):
                stroke_protect |= cm
                continue
            # Component must overlap the inner requested bbox
            if cm[iy0:iy1, ix0:ix1].any():
                glyph_mask |= cm

        # Extract original ink color & tight cap height BEFORE erasing
        if glyph_mask.any():
            gy_s, gx_s = np.where(glyph_mask)
            tight_bb = [
                float(rx0 + int(gx_s.min())),
                float(ry0 + int(gy_s.min())),
                float(rx0 + int(gx_s.max()) + 1),
                float(ry0 + int(gy_s.max()) + 1),
            ]
            ink_diffs = fg_diff[glyph_mask]
            strong_thresh = np.percentile(ink_diffs, 55)
            strong_pixels = roi[glyph_mask][ink_diffs >= strong_thresh]
            med_ink = np.median(strong_pixels, axis=0) if len(strong_pixels) else np.array([20, 24, 31])
            detected_rgba = (int(med_ink[0]), int(med_ink[1]), int(med_ink[2]), 255)
            orig_lines_n = max(1, len(composed["original_text"].splitlines()))
            est_px = max(9.0, min(42.0, ((tight_bb[3] - tight_bb[1]) / orig_lines_n) * 1.16))
        else:
            tight_bb = list(bb)
            detected_rgba = (20, 24, 31, 255)
            est_px = max(10.0, (bb[3] - bb[1]) * 0.78)

        erase_dilated = _dilate_bool(glyph_mask, radius=2) & (~_dilate_bool(stroke_protect, radius=1))
        clean_rgb[ry0:ry1, rx0:rx1] = _inpaint_glyph_patch(roi, erase_dilated, bg_rgb)
        erased_union_mask[ry0:ry1, rx0:rx1] |= erase_dilated
        protected_strokes_mask[ry0:ry1, rx0:rx1] |= stroke_protect

        if entry.get("color"):
            color_rgba = parse_css_color(str(entry["color"]), detected_rgba)
        elif matched_pdf is not None:
            r, g, b = matched_pdf["rgb"]
            color_rgba = (r, g, b, 255)
        else:
            color_rgba = detected_rgba

        orig_font_px = float(entry.get("font_size") or (matched_pdf["font_px"] if matched_pdf else est_px))
        align = str(entry.get("align") or "center").lower()
        cx_t = (tight_bb[0] + tight_bb[2]) * 0.5
        cy_t = (tight_bb[1] + tight_bb[3]) * 0.5
        ax_t = tight_bb[0] if align in ("left", "start") else (tight_bb[2] if align in ("right", "end") else cx_t)

        targets.append({
            "label_id": str(entry.get("id") or f"L{e_idx:02d}"),
            "composed": composed,
            "orig_bbox": [round(v, 2) for v in tight_bb],
            "requested_bbox": [round(v, 2) for v in bb],
            "anchor_xy": (ax_t, cy_t),
            "align": align,
            "explicit_align": bool(entry.get("align")),
            "orig_font_px": round(orig_font_px, 2),
            "color_rgba": color_rgba,
            "local_bg_rgb": bg_rgb,
            "container_bbox": None,
            "free_span_bbox": None,
            "group_id": entry.get("group"),
        })

    # Discover enclosing containers and local free spans on clean_rgb (after all old target glyphs are erased!)
    global_border = np.concatenate([clean_rgb[0, :], clean_rgb[-1, :], clean_rgb[:, 0], clean_rgb[:, -1]], axis=0)
    global_bg = np.median(global_border, axis=0)
    obstacle_mask = (
        np.max(np.abs(clean_rgb.astype(np.int16) - global_bg.astype(np.int16)), axis=2) > 24
    ) | protected_strokes_mask

    for t in targets:
        cbox, fspan = _discover_free_span_or_container(clean_rgb, t["orig_bbox"], t["local_bg_rgb"])
        if t.get("container_bbox") is None and cbox is not None:
            t["container_bbox"] = cbox
            # Clear uniform container interior fill from obstacle_mask while keeping strokes/icons inside
            x0i = max(0, int(round(cbox[0] + 2)))
            y0i = max(0, int(round(cbox[1] + 2)))
            x1i = min(w, int(round(cbox[2] - 2)))
            y1i = min(h, int(round(cbox[3] - 2)))
            patch = clean_rgb[y0i:y1i, x0i:x1i]
            if patch.size >= 12:
                obstacle_mask[y0i:y1i, x0i:x1i] = (
                    np.max(np.abs(patch.astype(np.int16) - t["local_bg_rgb"].astype(np.int16)), axis=2) > 25
                ) | protected_strokes_mask[y0i:y1i, x0i:x1i]
        t["free_span_bbox"] = fspan

    fixed_text_bboxes = [
        sp["bbox"] for si, sp in enumerate(pdf_spans) if si not in used_pdf_spans
    ]

    solve_global_layout(float(w), float(h), targets, fixed_text_bboxes, obstacle_mask, font_stack, typography_cfg)

    # Render crisp anti-aliased typography onto clean_rgb
    cfg = typography_cfg or {}
    sec_scale = float(cfg.get("bilingual_secondary_scale", 0.88))
    gap_ratio = float(cfg.get("line_gap_ratio", 0.18))
    canvas_pil = Image.fromarray(clean_rgb).convert("RGBA")

    rendered_mask = erased_union_mask.copy()
    for t in targets:
        pb = t["placed_bbox"]
        font_stack.render_block_to_canvas(
            canvas=canvas_pil,
            box_xy=(pb[0], pb[1]),
            lines_spec=t["lines_spec"],
            primary_px=t["chosen_px"],
            fill_rgba=t["color_rgba"],
            align=t["align"],
            secondary_scale=sec_scale,
            line_gap_ratio=gap_ratio,
        )
        x0i = max(0, int(math.floor(pb[0] - 3)))
        y0i = max(0, int(math.floor(pb[1] - 3)))
        x1i = min(w, int(math.ceil(pb[2] + 3)))
        y1i = min(h, int(math.ceil(pb[3] + 3)))
        rendered_mask[y0i:y1i, x0i:x1i] = True

    final_rgb_pil = canvas_pil.convert("RGB")
    saved_rgb = _save_rgb_deliverable(np.array(final_rgb_pil), output_path)

    outside = ~rendered_mask
    lossy_tol = 4 if output_path.suffix.lower() in (".jpg", ".jpeg") else 0
    if int(outside.sum()) > 0:
        diff_out = np.max(np.abs(orig_rgb.astype(np.int16) - saved_rgb.astype(np.int16)), axis=2) > lossy_tol
        unchanged_ratio = float(1.0 - (diff_out & outside).sum() / outside.sum())
    else:
        unchanged_ratio = 1.0

    return build_verification_bundle(
        targets=targets,
        fixed_text_bboxes=fixed_text_bboxes,
        lang_cfg=lang_cfg,
        source_format=source_format,
        canvas_size=(float(w), float(h)),
        non_text_ast_identical=None,
        outside_mask_unchanged_ratio=unchanged_ratio,
        requested_count=requested_count,
        unmatched_items=unmatched_items,
    )


# ---------------------------------------------------------------------------
# Verification Bundle & Image-Gen Composite Guardrail
# ---------------------------------------------------------------------------

def build_verification_bundle(
    targets: list[dict[str, Any]],
    fixed_text_bboxes: list[list[float]],
    lang_cfg: dict[str, Any],
    source_format: str,
    canvas_size: tuple[float, float],
    non_text_ast_identical: bool | None,
    outside_mask_unchanged_ratio: float,
    requested_count: int | None = None,
    unmatched_items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build item-by-item `label_check_report` and overall four-dimension rubric metrics."""
    mode = lang_cfg["language_mode"]
    unmatched = list(unmatched_items or [])
    req_total = requested_count if requested_count is not None else (len(targets) + len(unmatched))
    items_report: list[dict[str, Any]] = []
    max_iou = 0.0
    all_text_exact = (len(unmatched) == 0 and len(targets) > 0)
    all_lang_ok = (len(unmatched) == 0 and len(targets) > 0)
    all_overlap_ok = True
    total_obstacle_overlap_px = 0

    placed_list = [t["placed_bbox"] for t in targets]
    for i, t in enumerate(targets):
        actual_text = "\n".join(ln["text"] for ln in t["lines_spec"])
        expected_text = t["composed"]["expected_text"]
        res_ok = bool(t["composed"].get("resolution_ok", True))
        acc = audit_scientific_accuracy(t["composed"]["original_text"], expected_text, actual_text)
        item_text_exact = res_ok and acc["exact_char_sequence_match"] and acc["numbers_match"]
        if not item_text_exact:
            all_text_exact = False

        # Language compliance check per item
        c_cjk = has_cjk(actual_text)
        if mode == "en":
            lang_pass = res_ok and (not c_cjk)
        elif mode == "zh":
            # Pure numeric/symbol/formula labels (e.g. "24.5 ± 0.8 μm" or "Fe₂O₃") have no CJK and are valid in zh mode
            lang_pass = res_ok and (c_cjk or not bool(re.search(r"[A-Za-z]{4,}", actual_text)))
        else:  # bilingual
            if t["composed"].get("zh_component") and t["composed"].get("en_component"):
                lang_pass = res_ok and c_cjk and bool(re.search(r"[A-Za-z]", actual_text))
            else:
                lang_pass = res_ok and acc["exact_char_sequence_match"]
        if not lang_pass:
            all_lang_ok = False

        item_max_iou = 0.0
        for j, ob in enumerate(placed_list):
            if i != j:
                item_max_iou = max(item_max_iou, bbox_iou(t["placed_bbox"], ob))
        for fb in fixed_text_bboxes:
            item_max_iou = max(item_max_iou, bbox_iou(t["placed_bbox"], fb))
        max_iou = max(max_iou, item_max_iou)
        obs_px = int(t.get("obstacle_overlap_px", 0))
        total_obstacle_overlap_px += obs_px
        ov_pass = (item_max_iou == 0.0)
        if not ov_pass:
            all_overlap_ok = False

        non_target_ok = (
            (non_text_ast_identical is True and outside_mask_unchanged_ratio >= 0.995)
            if non_text_ast_identical is not None
            else (outside_mask_unchanged_ratio >= 0.995)
        )

        items_report.append({
            "label_id": t["label_id"],
            "original_text": t["composed"]["original_text"],
            "expected_text": expected_text,
            "actual_rendered_text": actual_text,
            "rendered_lines": [ln["text"] for ln in t["lines_spec"]],
            "language_mode": mode,
            "resolution_ok": res_ok,
            "resolution_issue": t["composed"].get("resolution_issue"),
            "language_check_pass": lang_pass,
            "text_and_symbol_exact": item_text_exact,
            "modifiers_preserved": acc["modifiers_preserved"],
            "scientific_symbols_verified": acc["scientific_symbols_verified"],
            "numbers_verified": acc["numbers_actual"],
            "original_bbox": t["orig_bbox"],
            "bbox": t["placed_bbox"],
            "original_font_size": round(float(t["orig_font_px"]), 2),
            "font_size": round(float(t["chosen_px"]), 2),
            "max_neighbor_iou": round(item_max_iou, 6),
            "overlap_check_pass": ov_pass,
            "obstacle_overlap_px": obs_px,
            "non_target_graphic_preserved": non_target_ok,
        })

    non_target_overall = (
        (non_text_ast_identical is True and outside_mask_unchanged_ratio >= 0.995)
        if non_text_ast_identical is not None
        else (outside_mask_unchanged_ratio >= 0.995)
    )
    all_matched = (len(unmatched) == 0 and len(items_report) == req_total and req_total > 0)

    return {
        "language_mode": mode,
        "language_resolution_source": lang_cfg.get("resolution_source", ""),
        "source_format": source_format,
        "canvas_size": [round(canvas_size[0], 2), round(canvas_size[1], 2)],
        "requested_target_labels": req_total,
        "total_target_labels": len(items_report),
        "unmatched_target_labels": len(unmatched),
        "unmatched_items": unmatched,
        "all_requested_labels_matched": all_matched,
        "all_text_and_symbols_accurate": all_text_exact and all_matched,
        "language_version_compliant": all_lang_ok and all_matched,
        "all_labels_overlap_free": all_overlap_ok,
        "total_obstacle_overlap_px": total_obstacle_overlap_px,
        "max_pairwise_label_iou": round(max_iou, 6),
        "non_text_ast_identical": non_text_ast_identical,
        "outside_mask_unchanged_ratio": round(outside_mask_unchanged_ratio, 6),
        "non_target_graphics_preserved": non_target_overall,
        "items": items_report,
    }


def composite_image_gen_candidate(
    source_image_path: Path,
    candidate_image_path: Path,
    edit_bboxes: list[list[float]],
    output_image_path: Path,
    feather_px: int = 2,
) -> dict[str, Any]:
    """Region-composited guardrail for external image-gen outputs.

    Restores 100% of original source pixels outside the dilated `edit_bboxes` so diffusion/VLM
    image-editing models can NEVER mutate non-target curves, colors, data markers, or background!
    """
    src_pil = Image.open(str(source_image_path)).convert("RGB")
    cand_pil = Image.open(str(candidate_image_path)).convert("RGB")
    w, h = src_pil.size
    if cand_pil.size != (w, h):
        cand_pil = cand_pil.resize((w, h), Image.Resampling.LANCZOS)

    src_arr = np.array(src_pil)
    cand_arr = np.array(cand_pil)

    raw_diff = np.max(np.abs(src_arr.astype(np.int16) - cand_arr.astype(np.int16)), axis=2) > 4
    mask = np.zeros((h, w), dtype=np.float32)
    hard_mask = np.zeros((h, w), dtype=bool)
    for bb in edit_bboxes:
        x0 = max(0, int(math.floor(bb[0] - 6)))
        y0 = max(0, int(math.floor(bb[1] - 6)))
        x1 = min(w, int(math.ceil(bb[2] + 6)))
        y1 = min(h, int(math.ceil(bb[3] + 6)))
        mask[y0:y1, x0:x1] = 1.0
        hard_mask[y0:y1, x0:x1] = True

    raw_outside_unchanged = float(1.0 - (raw_diff & (~hard_mask)).sum() / max(1, (~hard_mask).sum()))

    # Soft 2px edge feather ONLY inside edit box boundary while keeping outside 100% exact
    if feather_px > 0:
        inner = mask.copy()
        for _ in range(feather_px):
            p = np.pad(inner, 1, mode="edge")
            inner = 0.25 * (p[:-2, 1:-1] + p[2:, 1:-1] + p[1:-1, :-2] + p[1:-1, 2:])
        alpha = np.where(hard_mask, inner, 0.0)[:, :, None]
    else:
        alpha = hard_mask.astype(np.float32)[:, :, None]

    comp = np.clip(np.round(src_arr * (1.0 - alpha) + cand_arr * alpha), 0, 255).astype(np.uint8)
    output_image_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(comp).save(str(output_image_path))

    post_diff = np.max(np.abs(src_arr.astype(np.int16) - comp.astype(np.int16)), axis=2) > 0
    post_outside_unchanged = float(1.0 - (post_diff & (~hard_mask)).sum() / max(1, (~hard_mask).sum()))
    return {
        "raw_candidate_outside_unchanged_ratio": round(raw_outside_unchanged, 6),
        "guarded_outside_unchanged_ratio": round(post_outside_unchanged, 6),
        "output_path": str(output_image_path),
    }
