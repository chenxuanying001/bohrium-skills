#!/usr/bin/env python3
"""Complex table reconstruction, baseline-aware formula normalization, and adaptive OCR / crop verification.

Capabilities:
1. Ruled & grid table reconstruction: builds 2D coordinate lattices from vector ruling segments,
   recovers merged cells (`rowspan` / `colspan`) where internal separators are absent, stitches
   cross-page continued tables (`Table N (Continued)` or matching column grids), and emits
   HTML (`rowspan`/`colspan`), Markdown, structured JSON cells, and 300-DPI table crops.
2. Formula & symbol reconstruction: groups multi-baseline math spans into logical equation bands,
   recovers subscripts (`_{...}`) and superscripts (`^{...}`) from span baseline shifts and font
   ratios, preserves Greek/math Unicode, extracts equation numbers `(1)`, and saves crops.
3. Scanned, hybrid, garbled, and occluded region handling: renders 300-DPI crops, detects dark
   redacted/damaged ink patches via pixel luminance statistics, runs local OCR when available,
   and emits explicit `[UNREADABLE]` uncertainty entries instead of hallucinating missing text.
"""
from __future__ import annotations

import html
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from preflight import count_garbled_chars, get_pymupdf, normalize_pdf_text

_LIGATURE_MAP = str.maketrans({
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
})
_MATH_REL_RE = re.compile(r"[=≈≠≤≥→⇌∑∏∫∂∇]")
_MATH_CHARS_RE = re.compile(r"[=±×÷≤≥≈≠∑∏∫∂∇∆Δα-ωΑ-Ωμλσπθφψω]")
_ORDINARY_PROSE_WORD_RE = re.compile(r"\b[A-Za-z]{5,}\b")
_EQ_NUM_ONLY_RE = re.compile(r"^\s*\((\d+[a-zA-Z]?|[IVX]+)\)\s*$")
_EQ_TRAIL_RE = re.compile(r"^(.*?)\s*\((\d+[a-zA-Z]?|[IVX]+)\)\s*$")
_TABLE_CAPTION_NEAR_RE = re.compile(
    r"^\s*(Table|Tbl\.|表)\s*(\d+[A-Za-z]?|[IVX]+)\s*(\(\s*Continued\s*\)|\(cont\.?\)|续表)?",
    re.IGNORECASE,
)


def _cluster_coords(vals: list[float], tol: float = 3.0) -> list[float]:
    if not vals:
        return []
    vals_sorted = sorted(vals)
    clusters: list[list[float]] = [[vals_sorted[0]]]
    for v in vals_sorted[1:]:
        if abs(v - clusters[-1][-1]) <= tol:
            clusters[-1].append(v)
        else:
            clusters.append([v])
    return [round(sum(c) / len(c), 2) for c in clusters]


def _segment_covers(
    segments: list[tuple[float, float, float]],
    coord: float,
    span_start: float,
    span_end: float,
    coord_tol: float = 3.5,
) -> bool:
    """Check if union of axis-aligned segments at `coord` covers >= 65% of [span_start, span_end]."""
    length = max(1.0, span_end - span_start)
    covered = 0.0
    intervals: list[tuple[float, float]] = []
    for c, s0, s1 in segments:
        if abs(c - coord) <= coord_tol:
            a = max(span_start, min(s0, s1))
            b = min(span_end, max(s0, s1))
            if b > a:
                intervals.append((a, b))
    if not intervals:
        return False
    intervals.sort()
    cur_a, cur_b = intervals[0]
    for a, b in intervals[1:]:
        if a <= cur_b + 2.0:
            cur_b = max(cur_b, b)
        else:
            covered += cur_b - cur_a
            cur_a, cur_b = a, b
    covered += cur_b - cur_a
    return (covered / length) >= 0.65


def _render_crop_png(
    page: Any | None,
    pdf_path: Path,
    page_num: int,
    bbox: list[float] | None,
    out_png: Path,
    dpi: int = 300,
    caps: dict[str, Any] | None = None,
) -> bool:
    """Render a page or bounding-box crop to PNG via PyMuPDF or Poppler pdftoppm."""
    out_png.parent.mkdir(parents=True, exist_ok=True)
    if page is not None:
        try:
            fitz = get_pymupdf()
            clip = None
            if bbox is not None and fitz is not None:
                pad = 4.0
                r = page.rect
                clip = fitz.Rect(
                    max(r.x0, bbox[0] - pad),
                    max(r.y0, bbox[1] - pad),
                    min(r.x1, bbox[2] + pad),
                    min(r.y1, bbox[3] + pad),
                )
            pix = page.get_pixmap(dpi=dpi, clip=clip, alpha=False)
            pix.save(str(out_png))
            return out_png.is_file()
        except Exception:
            pass

    pdftoppm = (caps or {}).get("cli_tools", {}).get("pdftoppm") or shutil.which("pdftoppm")
    if pdftoppm:
        prefix = out_png.with_suffix("")
        proc = subprocess.run(
            [pdftoppm, "-png", "-r", str(dpi), "-singlefile", "-f", str(page_num), "-l", str(page_num), str(pdf_path), str(prefix)],
            capture_output=True,
            timeout=45,
        )
        return proc.returncode == 0 and out_png.is_file()
    return False


def _extract_vector_segments(page: Any) -> tuple[list[tuple[float, float, float]], list[tuple[float, float, float]]]:
    """Extract horizontal (y, x0, x1) and vertical (x, y0, y1) ruling segments from PyMuPDF drawings."""
    h_segs: list[tuple[float, float, float]] = []
    v_segs: list[tuple[float, float, float]] = []
    try:
        drawings = page.get_drawings()
    except Exception:
        return h_segs, v_segs

    for d in drawings:
        for item in d.get("items", []):
            kind = item[0]
            if kind == "l":
                p1, p2 = item[1], item[2]
                x0, y0, x1, y1 = float(p1.x), float(p1.y), float(p2.x), float(p2.y)
                if abs(y1 - y0) <= 2.0 and abs(x1 - x0) >= 12.0:
                    h_segs.append((0.5 * (y0 + y1), min(x0, x1), max(x0, x1)))
                elif abs(x1 - x0) <= 2.0 and abs(y1 - y0) >= 10.0:
                    v_segs.append((0.5 * (x0 + x1), min(y0, y1), max(y0, y1)))
            elif kind == "re":
                r = item[1]
                x0, y0, x1, y1 = float(r.x0), float(r.y0), float(r.x1), float(r.y1)
                w, h = x1 - x0, y1 - y0
                if w >= 12.0 and h <= 2.5:
                    h_segs.append((0.5 * (y0 + y1), x0, x1))
                elif h >= 10.0 and w <= 2.5:
                    v_segs.append((0.5 * (x0 + x1), y0, y1))
                elif w >= 20.0 and h >= 15.0:
                    h_segs.append((y0, x0, x1))
                    h_segs.append((y1, x0, x1))
                    v_segs.append((x0, y0, y1))
                    v_segs.append((x1, y0, y1))
    return h_segs, v_segs


def _group_segments_into_table_boxes(
    h_segs: list[tuple[float, float, float]],
    v_segs: list[tuple[float, float, float]],
) -> list[list[float]]:
    """Cluster intersecting/nearby horizontal and vertical segments into distinct table bounding boxes."""
    if len(h_segs) < 3 or len(v_segs) < 2:
        return []
    # Build intervals along Y where horizontal segments live
    h_sorted = sorted(h_segs, key=lambda s: s[0])
    y_clusters: list[list[tuple[float, float, float]]] = [[h_sorted[0]]]
    for seg in h_sorted[1:]:
        if seg[0] - y_clusters[-1][-1][0] <= 75.0:
            y_clusters[-1].append(seg)
        else:
            y_clusters.append([seg])

    boxes: list[list[float]] = []
    for h_grp in y_clusters:
        ys = _cluster_coords([s[0] for s in h_grp], tol=3.0)
        if len(ys) < 3:
            continue
        y_min, y_max = min(ys), max(ys)
        x_min = min(s[1] for s in h_grp)
        x_max = max(s[2] for s in h_grp)
        matching_v = [
            v for v in v_segs
            if v[0] >= x_min - 6.0 and v[0] <= x_max + 6.0 and v[2] >= y_min - 6.0 and v[1] <= y_max + 6.0
        ]
        xs = _cluster_coords([v[0] for v in matching_v], tol=3.0)
        if len(xs) >= 3 and (x_max - x_min) >= 100.0 and (y_max - y_min) >= 30.0:
            boxes.append([round(min(x_min, min(xs)), 2), round(y_min, 2), round(max(x_max, max(xs)), 2), round(y_max, 2)])
    return boxes


def _find_nearby_caption(page_dict: dict[str, Any], tbox: list[float]) -> tuple[str | None, str | None, bool]:
    """Look within 50 pt above (or 35 pt below) table box with horizontal X-overlap for Table N caption."""
    best_txt: str | None = None
    best_dist = 999.0
    for blk in page_dict.get("blocks", []):
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines", []):
            lb = ln.get("bbox", [0, 0, 0, 0])
            x_overlap = min(tbox[2], float(lb[2])) - max(tbox[0], float(lb[0]))
            if x_overlap < 25.0:
                continue
            txt = normalize_pdf_text("".join(sp.get("text", "") for sp in ln.get("spans", []))).strip()
            if not txt:
                continue
            m = _TABLE_CAPTION_NEAR_RE.match(txt)
            if not m:
                continue
            # Prefer caption above table
            if 0.0 <= (tbox[1] - lb[3]) <= 50.0:
                dist = tbox[1] - lb[3]
                if dist < best_dist:
                    best_dist = dist
                    best_txt = txt
            elif 0.0 <= (lb[1] - tbox[3]) <= 35.0 and best_txt is None:
                best_txt = txt

    if not best_txt:
        return None, None, False
    m = _TABLE_CAPTION_NEAR_RE.match(best_txt)
    tbl_num = m.group(2) if m else None
    is_cont = bool(m and m.group(3)) or ("continued" in best_txt.lower()) or ("续表" in best_txt)
    return best_txt, tbl_num, is_cont


def _render_table_html_and_markdown(
    cells: list[dict[str, Any]],
    n_rows: int,
    n_cols: int,
) -> tuple[str, str, list[list[str]]]:
    """Build exact HTML table (with rowspan/colspan) and expanded 2D Markdown grid."""
    cell_by_origin = {(c["row"], c["col"]): c for c in cells}
    covered: set[tuple[int, int]] = set()
    expanded = [["" for _ in range(n_cols)] for _ in range(n_rows)]

    html_lines = ["<table>"]
    for r in range(n_rows):
        html_lines.append("  <tr>")
        tag = "th" if r == 0 else "td"
        for c in range(n_cols):
            if (r, c) in covered:
                continue
            cell = cell_by_origin.get((r, c))
            if cell is None:
                html_lines.append(f"    <{tag}></{tag}>")
                continue
            rs = int(cell["row_span"])
            cs = int(cell["col_span"])
            txt = cell["text"]
            attrs = []
            if rs > 1:
                attrs.append(f'rowspan="{rs}"')
            if cs > 1:
                attrs.append(f'colspan="{cs}"')
            attr_str = (" " + " ".join(attrs)) if attrs else ""
            html_lines.append(f"    <{tag}{attr_str}>{html.escape(txt)}</{tag}>")
            for dr in range(rs):
                for dc in range(cs):
                    if dr > 0 or dc > 0:
                        covered.add((r + dr, c + dc))
                    if r + dr < n_rows and c + dc < n_cols:
                        expanded[r + dr][c + dc] = txt if (dr == 0 and dc == 0) else f"↳({txt})"
        html_lines.append("  </tr>")
    html_lines.append("</table>")

    md_lines: list[str] = []
    if n_rows > 0 and n_cols > 0:
        hdr = [expanded[0][c].replace("|", "\\|") for c in range(n_cols)]
        md_lines.append("| " + " | ".join(hdr) + " |")
        md_lines.append("| " + " | ".join(["---"] * n_cols) + " |")
        for r in range(1, n_rows):
            row_vals = [expanded[r][c].replace("|", "\\|") for c in range(n_cols)]
            md_lines.append("| " + " | ".join(row_vals) + " |")

    return "\n".join(html_lines), "\n".join(md_lines), expanded


def _heading_rows(part):
    grid = part["grid_expanded"]
    first = [c for c in part["cells"] if not c["row"]]
    # Require spanning geometry and distinct non-numeric children, not simply two similar rows.
    if len(grid) > 2 and any(c["col_span"] > 1 for c in first):
        labels = [s.strip() for s in grid[1] if s and not s.startswith("↳(")]
        if len(set(labels)) >= 2 and all(re.search(r"[^\W\d_]", s) and
                not re.match(r"^[+−.\d-]", s) for s in labels):
            return 2
    return 1


def _headers(part, count):
    # Preserve case and unit prefixes. A space is not a unit conversion.
    return [tuple(" ".join(v.split()) for v in row) for row in part["grid_expanded"][:count]]


def _continuation_skip(first, nxt):
    depth = _heading_rows(first)
    a, b = _headers(first, depth), _headers(nxt, depth)
    if a and a == b and any(a[0]):
        return depth
    # Headerless continued data must resemble the preceding numeric columns.
    def signature(row):
        return [bool(re.fullmatch(r"[<≥≤>±+\-−.\d][\d., ±eE+\-−%]*", s.strip())) for s in row]
    grid = first["grid_expanded"]
    if (a and b and a[0] != b[0] and nxt.get("is_continuation_part") and
            first.get("table_number") and first["table_number"] == nxt.get("table_number") and
            len(grid) > depth and any(signature(grid[-1])) and
            signature(grid[-1]) == signature(b[0]) and not any(signature(a[0]))):
        return 0
    return None


def _column_paths(part, depth):
    paths = []
    for column in zip(*_headers(part, depth)):
        path = []
        for val in column:
            label = val[2:-1] if val.startswith("↳(") and val.endswith(")") else val
            if label and (not path or path[-1] != label):
                path.append(label)
        paths.append(" / ".join(path))
    return paths


def extract_tables_from_pdf(
    pdf_path: Path,
    profile: dict[str, Any],
    work_dir: Path,
    caps: dict[str, Any] | None = None,
    doc_prefix: str = "d1",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[int, list[list[float]]]]:
    """Extract ruled/merged-cell tables per page and stitch cross-page continued tables."""
    if profile.get("locked") or not profile.get("exists"):
        return [], [], {}

    fitz = get_pymupdf()
    tables: list[dict[str, Any]] = []
    page_heights = {}
    table_bboxes_by_page: dict[int, list[list[float]]] = {}
    crops_dir = work_dir / "crops"

    if fitz is not None:
        doc = fitz.open(pdf_path)
        if getattr(doc, "needs_pass", False):
            doc.authenticate("")

        for pinfo in profile.get("pages", []):
            p_idx = int(pinfo["pdf_page_index"])
            p_num = int(pinfo["page"])
            printed_label = pinfo.get("printed_page_label")
            page = doc[p_idx]
            page_heights[p_num] = float(page.rect.height)
            page_dict = page.get_text("dict")
            h_segs, v_segs = _extract_vector_segments(page)
            tboxes = _group_segments_into_table_boxes(h_segs, v_segs)

            for t_i, tbox in enumerate(tboxes, start=1):
                local_h = [s for s in h_segs if tbox[1] - 4 <= s[0] <= tbox[3] + 4 and s[2] >= tbox[0] and s[1] <= tbox[2]]
                local_v = [s for s in v_segs if tbox[0] - 4 <= s[0] <= tbox[2] + 4 and s[2] >= tbox[1] and s[1] <= tbox[3]]
                ys = _cluster_coords([s[0] for s in local_h], tol=3.0)
                xs = _cluster_coords([s[0] for s in local_v], tol=3.0)
                n_rows = len(ys) - 1
                n_cols = len(xs) - 1
                if n_rows < 2 or n_cols < 2:
                    continue

                # Solve merged cells via missing internal ruling segments
                visited = [[False for _ in range(n_cols)] for _ in range(n_rows)]
                merged_regions: list[tuple[int, int, int, int, list[float]]] = []
                for r in range(n_rows):
                    for c in range(n_cols):
                        if visited[r][c]:
                            continue
                        # Expand horizontally while vertical separator at xs[c + cs] is absent and slot is unvisited
                        cs = 1
                        while (
                            (c + cs) < n_cols
                            and not visited[r][c + cs]
                            and not _segment_covers(local_v, xs[c + cs], ys[r], ys[r + 1])
                        ):
                            cs += 1
                        # Expand vertically while horizontal separator at ys[r + rs] is absent across [xs[c], xs[c+cs]]
                        rs = 1
                        while (r + rs) < n_rows:
                            can_expand = True
                            for sub_c in range(c, c + cs):
                                if visited[r + rs][sub_c] or _segment_covers(local_h, ys[r + rs], xs[sub_c], xs[sub_c + 1]):
                                    can_expand = False
                                    break
                            if not can_expand:
                                break
                            rs += 1
                        for dr in range(rs):
                            for dc in range(cs):
                                visited[r + dr][c + dc] = True
                        cbbox = [round(xs[c], 2), round(ys[r], 2), round(xs[c + cs], 2), round(ys[r + rs], 2)]
                        merged_regions.append((r, c, rs, cs, cbbox))

                # Collect text spans inside table box and map to merged cells
                t_spans: list[tuple[float, float, str]] = []
                for blk in page_dict.get("blocks", []):
                    if blk.get("type") != 0:
                        continue
                    for ln in blk.get("lines", []):
                        for sp in ln.get("spans", []):
                            txt = normalize_pdf_text(sp.get("text", "")).strip()
                            if not txt:
                                continue
                            sb = sp.get("bbox", [0, 0, 0, 0])
                            cx = 0.5 * (sb[0] + sb[2])
                            cy = 0.5 * (sb[1] + sb[3])
                            if tbox[0] - 3 <= cx <= tbox[2] + 3 and tbox[1] - 3 <= cy <= tbox[3] + 3:
                                t_spans.append((cy, cx, txt))

                # Assign each text span to at most one merged cell (strict disjoint ownership)
                t_spans_sorted = sorted(t_spans)
                assigned_span_ids: set[int] = set()
                cells: list[dict[str, Any]] = []
                has_merged = False
                for r, c, rs, cs, cbbox in merged_regions:
                    if rs > 1 or cs > 1:
                        has_merged = True
                    cell_txts: list[str] = []
                    for sp_idx, (cy, cx, txt) in enumerate(t_spans_sorted):
                        if sp_idx in assigned_span_ids:
                            continue
                        if cbbox[0] - 2.0 <= cx <= cbbox[2] + 2.0 and cbbox[1] - 2.0 <= cy <= cbbox[3] + 2.0:
                            cell_txts.append(txt)
                            assigned_span_ids.add(sp_idx)
                    cells.append({
                        "row": r,
                        "col": c,
                        "row_span": rs,
                        "col_span": cs,
                        "bbox": cbbox,
                        "text": " ".join(cell_txts).strip(),
                        "page": p_num,
                    })

                html_str, md_str, expanded_grid = _render_table_html_and_markdown(cells, n_rows, n_cols)
                caption_txt, tbl_num, is_cont = _find_nearby_caption(page_dict, tbox)
                table_id = f"{doc_prefix}_p{p_num}_table_{t_i:02d}"
                crop_ok = _render_crop_png(page, pdf_path, p_num, tbox, crops_dir / f"{table_id}.png", dpi=300, caps=caps)
                crop_rel = f"crops/{table_id}.png" if crop_ok else None

                table_bboxes_by_page.setdefault(p_num, []).append(tbox)
                tables.append({
                    "doc_id": profile["doc_id"],
                    "table_id": table_id,
                    "table_number": tbl_num,
                    "caption": caption_txt,
                    "is_continuation_part": is_cont,
                    "page": p_num,
                    "pdf_page_index": p_idx,
                    "printed_page_label": printed_label,
                    "bbox": tbox,
                    "n_rows": n_rows,
                    "n_cols": n_cols,
                    "has_merged_cells": has_merged,
                    "cells": cells,
                    "grid_expanded": expanded_grid,
                    "html": html_str,
                    "markdown": md_str,
                    "crop_path": crop_rel,
                    "extractor": "pymupdf:ruled_grid",
                    "confidence": 0.96,
                    "warnings": [],
                })

        doc.close()
    elif (caps or {}).get("python_modules", {}).get("pdfplumber"):
        import pdfplumber  # type: ignore

        with pdfplumber.open(str(pdf_path)) as pdf:
            for pinfo in profile.get("pages", []):
                p_idx = int(pinfo["pdf_page_index"])
                p_num = int(pinfo["page"])
                printed_label = pinfo.get("printed_page_label")
                page = pdf.pages[p_idx]
                found_tbls = page.find_tables() or []
                for t_i, ft in enumerate(found_tbls, start=1):
                    raw_rows = ft.extract() or []
                    if len(raw_rows) < 2 or not raw_rows[0]:
                        continue
                    n_rows = len(raw_rows)
                    n_cols = max(len(r) for r in raw_rows)
                    tbox = [round(float(v), 2) for v in ft.bbox]
                    cells = []
                    for r_idx, row in enumerate(raw_rows):
                        for c_idx in range(n_cols):
                            val = normalize_pdf_text(str(row[c_idx] or "")).strip() if c_idx < len(row) and row[c_idx] is not None else ""
                            cells.append({"row": r_idx, "col": c_idx, "row_span": 1, "col_span": 1, "bbox": tbox, "text": val, "page": p_num})
                    html_str, md_str, expanded_grid = _render_table_html_and_markdown(cells, n_rows, n_cols)
                    table_id = f"{doc_prefix}_p{p_num}_table_{t_i:02d}"
                    crop_ok = _render_crop_png(None, pdf_path, p_num, tbox, crops_dir / f"{table_id}.png", dpi=250, caps=caps)
                    table_bboxes_by_page.setdefault(p_num, []).append(tbox)
                    tables.append({
                        "doc_id": profile["doc_id"],
                        "table_id": table_id,
                        "table_number": None,
                        "caption": None,
                        "is_continuation_part": False,
                        "page": p_num,
                        "pdf_page_index": p_idx,
                        "printed_page_label": printed_label,
                        "bbox": tbox,
                        "n_rows": n_rows,
                        "n_cols": n_cols,
                        "has_merged_cells": False,
                        "cells": cells,
                        "grid_expanded": expanded_grid,
                        "html": html_str,
                        "markdown": md_str,
                        "crop_path": f"crops/{table_id}.png" if crop_ok else None,
                        "extractor": "pdfplumber:find_tables",
                        "confidence": 0.88,
                        "warnings": [],
                    })

    # Stitch cross-page continued tables conservatively (preserving original part IDs & per-row provenance)
    stitched_tables: list[dict[str, Any]] = []
    used_indices: set[int] = set()
    for i, t_cur in enumerate(tables):
        if i in used_indices:
            continue
        parts = [t_cur]
        used_indices.add(i)
        for j in range(i + 1, len(tables)):
            if j in used_indices:
                continue
            t_nxt = tables[j]
            if t_nxt["page"] != parts[-1]["page"] + 1:
                continue
            same_cols = t_nxt["n_cols"] == parts[-1]["n_cols"]
            n0 = parts[0].get("table_number")
            n1 = t_nxt.get("table_number")
            conflicting_num = (n0 is not None and n1 is not None and n0 != n1)
            same_num = (n0 is not None and n0 == n1)
            near_boundary = (parts[-1]["bbox"][3] >= 0.78 * page_heights.get(parts[-1]["page"], 840)
                             and t_nxt["bbox"][1] <= 0.23 * page_heights.get(t_nxt["page"], 800))
            if same_cols and not conflicting_num and (t_nxt["is_continuation_part"] or (same_num and near_boundary)):
                skip = _continuation_skip(parts[0], t_nxt)
                if skip is None or (not same_num and not t_nxt.get("table_number")):
                    note = f'Check table header, number and units: {parts[0]["table_id"]} / {t_nxt["table_id"]}'
                    for item in (parts[0], t_nxt):
                        if note not in item["warnings"]:
                            item["warnings"].append(note)
                    continue
                parts.append(t_nxt)
                used_indices.add(j)

        if len(parts) > 1:
            depth = _heading_rows(parts[0])
            headings = _column_paths(parts[0], depth)
            skipped = {}
            combined_rows: list[dict[str, Any]] = []
            for p_idx_part, part in enumerate(parts):
                skip = _continuation_skip(parts[0], part) if p_idx_part else 0
                skipped[part["table_id"]] = skip
                for r_idx, row_vals in enumerate(part["grid_expanded"]):
                    # Deduplicate repeated header row on continuation pages while recording provenance
                    if r_idx < skip:
                        continue
                    combined_rows.append({
                        "source_table_id": part["table_id"],
                        "page": part["page"],
                        "printed_page_label": part["printed_page_label"],
                        "row_index_in_part": r_idx,
                        "is_header": (p_idx_part == 0 and r_idx < depth),
                        "values": row_vals,
                    })

            md_stitched: list[str] = []
            if combined_rows:
                h_vals = [v.replace("|", "\\|") for v in headings]
                md_stitched.append("| " + " | ".join(h_vals) + " | Source Page |")
                md_stitched.append("| " + " | ".join(["---"] * (len(h_vals) + 1)) + " |")
                for cr in combined_rows[depth:]:
                    r_vals = [v.replace("|", "\\|") for v in cr["values"]]
                    md_stitched.append("| " + " | ".join(r_vals) + f" | p.{cr['page']} |")

            stitched_tables.append({
                "stitched_table_id": f"stitched_{parts[0]['table_id']}_to_{parts[-1]['table_id']}",
                "table_number": parts[0].get("table_number"),
                "caption": parts[0].get("caption"),
                "member_table_ids": [p["table_id"] for p in parts],
                "pages": [p["page"] for p in parts],
                "n_cols": parts[0]["n_cols"],
                "header_depth": depth, "column_paths": headings,
                "skipped_header_rows": skipped,
                "total_data_rows": max(0, len(combined_rows) - depth),
                "rows_with_provenance": combined_rows,
                "markdown": "\n".join(md_stitched),
            })

    return tables, stitched_tables, table_bboxes_by_page


def extract_equations_from_pdf(
    pdf_path: Path,
    profile: dict[str, Any],
    table_bboxes_by_page: dict[int, list[list[float]]],
    work_dir: Path,
    caps: dict[str, Any] | None = None,
    doc_prefix: str = "d1",
) -> tuple[list[dict[str, Any]], dict[int, list[list[float]]]]:
    """Detect displayed equations, reconstruct baseline-shifted sub/superscripts, and preserve Greek symbols."""
    if profile.get("locked") or not profile.get("exists"):
        return [], {}
    fitz = get_pymupdf()
    if fitz is None:
        return [], {}

    doc = fitz.open(pdf_path)
    if getattr(doc, "needs_pass", False):
        doc.authenticate("")

    equations: list[dict[str, Any]] = []
    eq_bboxes_by_page: dict[int, list[list[float]]] = {}
    crops_dir = work_dir / "crops"

    for pinfo in profile.get("pages", []):
        p_idx = int(pinfo["pdf_page_index"])
        p_num = int(pinfo["page"])
        printed_label = pinfo.get("printed_page_label")
        page = doc[p_idx]
        page_w = float(pinfo.get("width", 595.0))
        t_boxes = table_bboxes_by_page.get(p_num, [])

        # Gather all non-table spans on this page
        spans_all: list[dict[str, Any]] = []
        for blk in page.get_text("dict").get("blocks", []):
            if blk.get("type") != 0:
                continue
            for ln in blk.get("lines", []):
                for sp in ln.get("spans", []):
                    txt = normalize_pdf_text(sp.get("text", ""))
                    if not txt.strip():
                        continue
                    sb = [round(float(v), 2) for v in sp.get("bbox", [0, 0, 0, 0])]
                    cx, cy = 0.5 * (sb[0] + sb[2]), 0.5 * (sb[1] + sb[3])
                    if any(tb[0] - 2 <= cx <= tb[2] + 2 and tb[1] - 2 <= cy <= tb[3] + 2 for tb in t_boxes):
                        continue
                    orig = sp.get("origin", [sb[0], sb[3]])
                    spans_all.append({
                        "text": txt,
                        "bbox": sb,
                        "size": float(sp.get("size", 10.0)),
                        "origin_x": float(orig[0]),
                        "origin_y": float(orig[1]),
                    })

        if not spans_all:
            continue

        # Cluster spans into vertical bands within ±7.5 pt around main baseline so sub/superscripts merge
        spans_all.sort(key=lambda s: (s["origin_y"], s["origin_x"]))
        bands: list[list[dict[str, Any]]] = []
        for sp in spans_all:
            placed = False
            for band in reversed(bands[-4:]):
                anchor_y = sum(x["origin_y"] * len(x["text"].strip()) for x in band) / max(1, sum(len(x["text"].strip()) for x in band))
                if abs(sp["origin_y"] - anchor_y) <= 7.5:
                    band.append(sp)
                    placed = True
                    break
            if not placed:
                bands.append([sp])

        eq_idx_page = 0
        for raw_band in bands:
            raw_band.sort(key=lambda s: s["origin_x"])
            # Split horizontal sub-bands across column gaps (> 42 pt) unless the trailing span is a pure right-margin eq number (1)
            sub_bands: list[list[dict[str, Any]]] = [[raw_band[0]]]
            for sp in raw_band[1:]:
                prev_x1 = max(x["bbox"][2] for x in sub_bands[-1])
                gap_x = sp["bbox"][0] - prev_x1
                is_right_eq_tag = bool(_EQ_NUM_ONLY_RE.match(sp["text"])) and sp["bbox"][0] >= 0.72 * page_w
                if gap_x > 42.0 and not is_right_eq_tag:
                    sub_bands.append([sp])
                else:
                    sub_bands[-1].append(sp)

            for band in sub_bands:
                raw_concat = " ".join(s["text"].strip() for s in band)
                x0 = min(s["bbox"][0] for s in band)
                y0 = min(s["bbox"][1] for s in band)
                x1 = max(s["bbox"][2] for s in band)
                y1 = max(s["bbox"][3] for s in band)

                has_math_rel = bool(_MATH_REL_RE.search(raw_concat))
                prose_words = [w for w in _ORDINARY_PROSE_WORD_RE.findall(raw_concat) if w.lower() not in {"const", "where", "exp", "log", "sin", "cos", "max", "min"}]
                if not has_math_rel or len(prose_words) >= 4:
                    continue

                has_right_eq_num = any(_EQ_NUM_ONLY_RE.match(s["text"]) and s["bbox"][0] >= 0.72 * page_w for s in band)
                has_trail_eq_num = bool(_EQ_TRAIL_RE.match(raw_concat))
                is_display_math = (len(_MATH_CHARS_RE.findall(raw_concat)) >= 2 and len(raw_concat) <= 160)
                if not (has_right_eq_num or has_trail_eq_num or is_display_math):
                    continue

                # Compute primary baseline and font size from top-size spans
                max_sz = max(s["size"] for s in band)
                main_spans = [s for s in band if s["size"] >= 0.88 * max_sz and not _EQ_NUM_ONLY_RE.match(s["text"])]
                if not main_spans:
                    main_spans = band
                base_y = sum(s["origin_y"] * len(s["text"].strip()) for s in main_spans) / max(1, sum(len(s["text"].strip()) for s in main_spans))
                main_sz = max(s["size"] for s in main_spans)

                eq_number: str | None = None
                parts_norm: list[str] = []
                for s in band:
                    stxt = s["text"].strip()
                    if _EQ_NUM_ONLY_RE.match(stxt) and s["bbox"][0] >= 0.70 * page_w:
                        eq_number = stxt
                        continue
                    dy = s["origin_y"] - base_y
                    is_small = s["size"] <= 0.86 * main_sz
                    if is_small and dy <= -1.5:
                        parts_norm.append(f"^{{{stxt}}}")
                    elif is_small and dy >= 1.5:
                        parts_norm.append(f"_{{{stxt}}}")
                    else:
                        if parts_norm and not parts_norm[-1].endswith(" "):
                            parts_norm.append(" " + stxt)
                        else:
                            parts_norm.append(stxt)

                norm_expr = "".join(parts_norm).strip()
                if eq_number is None:
                    m_tr = _EQ_TRAIL_RE.match(norm_expr)
                    if m_tr:
                        norm_expr = m_tr.group(1).strip()
                        eq_number = f"({m_tr.group(2)})"

                eq_idx_page += 1
                eq_id = f"{doc_prefix}_p{p_num}_eq_{eq_idx_page:02d}"
                ebbox = [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)]
                crop_ok = _render_crop_png(page, pdf_path, p_num, ebbox, crops_dir / f"{eq_id}.png", dpi=350, caps=caps)
                crop_rel = f"crops/{eq_id}.png" if crop_ok else None
                eq_bboxes_by_page.setdefault(p_num, []).append(ebbox)

                g_cnt, _ = count_garbled_chars(norm_expr)
                equations.append({
                    "doc_id": profile["doc_id"],
                    "equation_id": eq_id,
                    "eq_number": eq_number,
                    "page": p_num,
                    "pdf_page_index": p_idx,
                    "printed_page_label": printed_label,
                    "bbox": ebbox,
                    "raw_text": raw_concat,
                    "normalized_text": norm_expr,
                    "crop_path": crop_rel,
                    "extractor": "pymupdf:baseline_math",
                    "confidence": 0.50 if g_cnt > 0 else 0.94,
                    "warnings": ["font_encoding_corrupted"] if g_cnt > 0 else [],
                })

    doc.close()
    return equations, eq_bboxes_by_page


def _detect_dark_occluded_patches(
    png_path: Path,
    page_bbox: list[float],
) -> list[dict[str, Any]]:
    """Detect solid dark redacted / damaged ink rectangles in a rendered page or region crop."""
    try:
        import numpy as np  # type: ignore
        from PIL import Image  # type: ignore
    except Exception:
        return []

    if not png_path.is_file():
        return []

    img = Image.open(png_path).convert("L")
    arr = np.asarray(img, dtype=np.float32)
    h_px, w_px = arr.shape
    if h_px < 40 or w_px < 80:
        return []

    # Scan horizontal rows for wide dark low-variance bands (mean < 58, row dark fraction > 0.35)
    dark_mask = arr < 58.0
    band_rows: list[int] = []
    patches: list[dict[str, Any]] = []

    def flush_band(rows_idx: list[int]) -> None:
        if len(rows_idx) < 22:
            return
        r0, r1 = rows_idx[0], rows_idx[-1]
        sub = dark_mask[r0 : r1 + 1, :]
        col_frac = sub.mean(axis=0)
        dark_cols = np.where(col_frac >= 0.80)[0]
        if len(dark_cols) < 110:
            return
        c0, c1 = int(dark_cols[0]), int(dark_cols[-1])
        patch_pixels = arr[r0 : r1 + 1, c0 : c1 + 1]
        # Distinguish a solid dark occlusion/redaction from normal sparse black text lines
        if float(patch_pixels.mean()) < 55.0 and float(patch_pixels.std()) < 26.0:
            px0 = page_bbox[0] + (c0 / w_px) * (page_bbox[2] - page_bbox[0])
            py0 = page_bbox[1] + (r0 / h_px) * (page_bbox[3] - page_bbox[1])
            px1 = page_bbox[0] + (c1 / w_px) * (page_bbox[2] - page_bbox[0])
            py1 = page_bbox[1] + (r1 / h_px) * (page_bbox[3] - page_bbox[1])
            patches.append({
                "pixel_bbox": [c0, r0, c1, r1],
                "bbox": [round(px0, 2), round(py0, 2), round(px1, 2), round(py1, 2)],
                "mean_luminance": round(float(patch_pixels.mean()), 2),
                "reason": "[UNREADABLE: occluded_or_damaged_dark_region]",
            })

    for r in range(h_px):
        # Check if there is a contiguous run of >= 110 dark pixels on this row
        if dark_mask[r].sum() >= 110:
            band_rows.append(r)
        else:
            flush_band(band_rows)
            band_rows = []
    flush_band(band_rows)
    return patches


def _run_local_ocr_on_image(png_path: Path, caps: dict[str, Any]) -> dict[str, Any]:
    """Run locally installed OCR engine (Tesseract CLI or RapidOCR) preserving temp preprocessing across fallbacks."""
    ocr_input = png_path
    try:
        from PIL import Image, ImageOps  # type: ignore

        im = Image.open(png_path).convert("L")
        im_enh = ImageOps.autocontrast(im, cutoff=1)
        enh_path = png_path.with_name(png_path.stem + "_enh.png")
        im_enh.save(enh_path)
        ocr_input = enh_path
    except Exception:
        pass

    try:
        tesseract_bin = caps.get("cli_tools", {}).get("tesseract")
        if tesseract_bin:
            try:
                proc = subprocess.run(
                    [tesseract_bin, str(ocr_input), "stdout", "--psm", "6"],
                    capture_output=True,
                    text=True,
                    timeout=45,
                )
                if proc.returncode == 0:
                    txt = normalize_pdf_text(proc.stdout or "").strip()
                    if txt:
                        return {
                            "engine": "tesseract_cli",
                            "status": "ok_needs_verification",
                            "text": txt,
                            "confidence": 0.78,
                        }
            except Exception:
                pass

        if caps.get("python_modules", {}).get("rapidocr"):
            try:
                from rapidocr_onnxruntime import RapidOCR  # type: ignore

                engine = RapidOCR()
                result, _ = engine(str(ocr_input))
                if result:
                    lines = [normalize_pdf_text(str(item[1])) for item in result if len(item) >= 2]
                    confs = [float(item[2]) for item in result if len(item) >= 3]
                    avg_conf = round(sum(confs) / max(1, len(confs)), 3)
                    return {
                        "engine": "rapidocr_onnxruntime",
                        "status": "ok" if avg_conf >= 0.75 else "low_confidence",
                        "text": "\n".join(lines),
                        "confidence": avg_conf,
                    }
            except Exception:
                pass

        return {
            "engine": "none",
            "status": "ocr_engine_unavailable_visual_crop_exported",
            "text": "",
            "confidence": 0.0,
        }
    finally:
        if ocr_input != png_path:
            ocr_input.unlink(missing_ok=True)


def process_visual_and_ocr_regions(
    pdf_path: Path,
    profile: dict[str, Any],
    layout_blocks: list[dict[str, Any]],
    work_dir: Path,
    caps: dict[str, Any],
    doc_prefix: str = "d1",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Process scanned pages, embedded unbacked raster regions, garbled blocks, and occluded patches."""
    if profile.get("locked") or not profile.get("exists"):
        return [], []

    fitz = get_pymupdf()
    doc = fitz.open(pdf_path) if fitz is not None else None
    if doc is not None and getattr(doc, "needs_pass", False):
        doc.authenticate("")

    crops_dir = work_dir / "crops"
    ocr_records: list[dict[str, Any]] = []
    uncertainties: list[dict[str, Any]] = []

    # 1. Flag garbled font blocks and render tight visual verification crops
    for blk in layout_blocks:
        if blk.get("garble_count", 0) > 0:
            p_num = int(blk["page"])
            p_idx = int(blk["pdf_page_index"])
            crop_name = f"{blk['block_id']}_garbled.png"
            crop_path = crops_dir / crop_name
            page_obj = doc[p_idx] if doc is not None else None
            crop_ok = _render_crop_png(page_obj, pdf_path, p_num, blk["bbox"], crop_path, dpi=350, caps=caps)
            ocr_res = _run_local_ocr_on_image(crop_path, caps) if crop_ok else {"engine": "none", "status": "no_crop", "text": "", "confidence": 0.0}
            uncertainties.append({
                "issue_type": "garbled_font_encoding",
                "doc_id": profile["doc_id"],
                "block_id": blk["block_id"],
                "page": p_num,
                "printed_page_label": blk.get("printed_page_label"),
                "bbox": blk["bbox"],
                "status": "ocr_recovered_needs_verification" if ocr_res["text"] else "unverifiable",
                "detail": (
                    f"Corrupted Private-Use / replacement glyphs detected ({blk['warnings']}). "
                    "Replaced unmapped glyph burst with [UNREADABLE] rather than guessing."
                ),
                "ocr_attempt": ocr_res,
                "crop_path": f"crops/{crop_name}" if crop_ok else None,
            })

    # 2. Process scanned pages and hybrid unbacked raster regions
    for pinfo in profile.get("pages", []):
        p_num = int(pinfo["page"])
        p_idx = int(pinfo["pdf_page_index"])
        printed_label = pinfo.get("printed_page_label")
        cls = pinfo.get("classification")
        page_obj = doc[p_idx] if doc is not None else None
        page_bbox = [0.0, 0.0, float(pinfo.get("width", 595.0)), float(pinfo.get("height", 842.0))]

        if cls == "scanned":
            crop_name = f"{doc_prefix}_p{p_num}_scanned_full.png"
            crop_path = crops_dir / crop_name
            crop_ok = _render_crop_png(page_obj, pdf_path, p_num, None, crop_path, dpi=250, caps=caps)
            ocr_res = _run_local_ocr_on_image(crop_path, caps) if crop_ok else {"engine": "none", "status": "no_crop", "text": "", "confidence": 0.0}
            dark_patches = _detect_dark_occluded_patches(crop_path, page_bbox) if crop_ok else []

            rec_id = f"{doc_prefix}_p{p_num}_ocr_full"
            crop_rel = f"crops/{crop_name}" if crop_ok else None
            ocr_records.append({
                "doc_id": profile["doc_id"],
                "region_id": rec_id,
                "region_type": "scanned_page",
                "page": p_num,
                "pdf_page_index": p_idx,
                "printed_page_label": printed_label,
                "bbox": page_bbox,
                "ocr_engine": ocr_res["engine"],
                "ocr_status": ocr_res["status"],
                "text": ocr_res["text"],
                "confidence": ocr_res["confidence"],
                "occluded_patches": dark_patches,
                "crop_path": crop_rel,
            })

            if not ocr_res["text"] or ocr_res["confidence"] < 0.80:
                uncertainties.append({
                    "issue_type": "scanned_page_requires_ocr_or_visual_read",
                    "doc_id": profile["doc_id"],
                    "region_id": rec_id,
                    "page": p_num,
                    "printed_page_label": printed_label,
                    "bbox": page_bbox,
                    "status": "requires_visual_inspection",
                    "detail": f"Page {p_num} has no selectable PDF text layer ({ocr_res['status']}, conf={ocr_res['confidence']}); verify against rendered PNG.",
                    "crop_path": crop_rel,
                })

            for patch_i, dp in enumerate(dark_patches, start=1):
                uncertainties.append({
                    "issue_type": "occluded_or_illegible_region",
                    "doc_id": profile["doc_id"],
                    "region_id": f"{doc_prefix}_p{p_num}_unreadable_{patch_i:02d}",
                    "page": p_num,
                    "printed_page_label": printed_label,
                    "bbox": dp["bbox"],
                    "status": "unverifiable",
                    "detail": f"{dp['reason']} detected on page {p_num} at bbox {dp['bbox']} (mean luminance={dp['mean_luminance']}); flagged unreadable without guessing.",
                    "crop_path": crop_rel,
                })

        elif cls in ("hybrid", "garbled"):
            for r_i, rbox in enumerate(pinfo.get("raster_regions", []), start=1):
                if not rbox.get("needs_ocr"):
                    continue
                rec_id = f"{doc_prefix}_p{p_num}_raster_{r_i:02d}"
                crop_name = f"{rec_id}.png"
                crop_path = crops_dir / crop_name
                crop_ok = _render_crop_png(page_obj, pdf_path, p_num, rbox["bbox"], crop_path, dpi=300, caps=caps)
                crop_rel = f"crops/{crop_name}" if crop_ok else None
                ocr_res = _run_local_ocr_on_image(crop_path, caps) if crop_ok else {"engine": "none", "status": "no_crop", "text": "", "confidence": 0.0}
                dark_patches = _detect_dark_occluded_patches(crop_path, rbox["bbox"]) if crop_ok else []
                ocr_records.append({
                    "doc_id": profile["doc_id"],
                    "region_id": rec_id,
                    "region_type": "embedded_raster_region",
                    "page": p_num,
                    "pdf_page_index": p_idx,
                    "printed_page_label": printed_label,
                    "bbox": rbox["bbox"],
                    "ocr_engine": ocr_res["engine"],
                    "ocr_status": ocr_res["status"],
                    "text": ocr_res["text"],
                    "confidence": ocr_res["confidence"],
                    "occluded_patches": dark_patches,
                    "crop_path": crop_rel,
                })
                if not ocr_res["text"] or ocr_res["confidence"] < 0.80:
                    uncertainties.append({
                        "issue_type": "embedded_raster_without_text_layer",
                        "doc_id": profile["doc_id"],
                        "region_id": rec_id,
                        "page": p_num,
                        "printed_page_label": printed_label,
                        "bbox": rbox["bbox"],
                        "status": "requires_visual_inspection",
                        "detail": f"Embedded raster image/table at page {p_num} bbox {rbox['bbox']} lacks selectable text layer ({ocr_res['status']}); PNG crop exported.",
                        "crop_path": crop_rel,
                    })
                for patch_i, dp in enumerate(dark_patches, start=1):
                    uncertainties.append({
                        "issue_type": "occluded_or_illegible_region",
                        "doc_id": profile["doc_id"],
                        "region_id": f"{rec_id}_unreadable_{patch_i:02d}",
                        "page": p_num,
                        "printed_page_label": printed_label,
                        "bbox": dp["bbox"],
                        "status": "unverifiable",
                        "detail": f"{dp['reason']} detected inside embedded raster on page {p_num} at bbox {dp['bbox']}; flagged unreadable without guessing.",
                        "crop_path": crop_rel,
                    })

    if doc is not None:
        doc.close()
    elif (caps or {}).get("python_modules", {}).get("pdfplumber"):
        import pdfplumber  # type: ignore

        with pdfplumber.open(str(pdf_path)) as pdf:
            for pinfo in profile.get("pages", []):
                p_idx = int(pinfo["pdf_page_index"])
                p_num = int(pinfo["page"])
                printed_label = pinfo.get("printed_page_label")
                page = pdf.pages[p_idx]
                found_tbls = page.find_tables() or []
                for t_i, ft in enumerate(found_tbls, start=1):
                    raw_rows = ft.extract() or []
                    if len(raw_rows) < 2 or not raw_rows[0]:
                        continue
                    n_rows = len(raw_rows)
                    n_cols = max(len(r) for r in raw_rows)
                    tbox = [round(float(v), 2) for v in ft.bbox]
                    cells = []
                    for r_idx, row in enumerate(raw_rows):
                        for c_idx in range(n_cols):
                            val = normalize_pdf_text(str(row[c_idx] or "")).strip() if c_idx < len(row) and row[c_idx] is not None else ""
                            cells.append({"row": r_idx, "col": c_idx, "row_span": 1, "col_span": 1, "bbox": tbox, "text": val, "page": p_num})
                    html_str, md_str, expanded_grid = _render_table_html_and_markdown(cells, n_rows, n_cols)
                    table_id = f"{doc_prefix}_p{p_num}_table_{t_i:02d}"
                    crop_ok = _render_crop_png(None, pdf_path, p_num, tbox, crops_dir / f"{table_id}.png", dpi=250, caps=caps)
                    table_bboxes_by_page.setdefault(p_num, []).append(tbox)
                    tables.append({
                        "doc_id": profile["doc_id"],
                        "table_id": table_id,
                        "table_number": None,
                        "caption": None,
                        "is_continuation_part": False,
                        "page": p_num,
                        "pdf_page_index": p_idx,
                        "printed_page_label": printed_label,
                        "bbox": tbox,
                        "n_rows": n_rows,
                        "n_cols": n_cols,
                        "has_merged_cells": False,
                        "cells": cells,
                        "grid_expanded": expanded_grid,
                        "html": html_str,
                        "markdown": md_str,
                        "crop_path": f"crops/{table_id}.png" if crop_ok else None,
                        "extractor": "pdfplumber:find_tables",
                        "confidence": 0.88,
                        "warnings": [],
                    })

    return ocr_records, uncertainties
