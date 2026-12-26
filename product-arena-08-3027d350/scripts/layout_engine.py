#!/usr/bin/env python3
"""Geometry-aware multi-column layout analysis and reading-order reconstruction.

Key capabilities:
1. Strips repeating headers, footers, and standalone page numbers out of body prose
   while retaining them with full page/bbox provenance.
2. Isolates bottom footnotes via horizontal separator rules, typography, and markers.
3. Detects horizontal gutters via X-occupancy projection profiles (1-, 2-, or 3-column),
   isolates full-width spanning blocks (titles, abstracts, wide figures/tables/captions),
   splits pages vertically into bands around spanning blocks, and orders columns left-to-right.
4. Conservatively de-hyphenates wrapped words and links cross-column and cross-page
   paragraph continuations without losing component block provenance.
5. Preserves and explicitly flags Private-Use / U+FFFD garbled spans instead of guessing.
"""
from __future__ import annotations

import re
import statistics
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from preflight import (
    count_garbled_chars,
    extract_standalone_page_label,
    get_pymupdf,
    normalize_pdf_text,
    normalize_running_band,
)

_CAPTION_RE = re.compile(
    r"^\s*(Figure|Fig\.|Table|Tbl\.|Scheme|Algorithm)\s*(\d+[A-Za-z]?|[IVX]+)\b",
    re.IGNORECASE,
)
_NUMBERED_HEADING_RE = re.compile(
    r"^\s*(\d+(?:\.\d+){0,3}|[IVX]{1,5}\.)\s+[A-Z\u4e00-\u9fff][^\n]{1,95}$"
)
_CANONICAL_HEADING_RE = re.compile(
    r"^\s*(Abstract|Introduction|Background|Related Work|Method|Methods|Methodology|"
    r"Experimental(?: Setup| Section)?|Materials and Methods|Results(?: and Discussion)?|"
    r"Discussion|Conclusion|Conclusions|References|Bibliography|Acknowledgments?|Appendix|"
    r"摘要|引言|方法|实验|结果与讨论|结论|参考文献)\s*$",
    re.IGNORECASE,
)
_ABSTRACT_PREFIX_RE = re.compile(r"^\s*(Abstract|摘要)\s*[—–\-:：]", re.IGNORECASE)
_FOOTNOTE_MARKER_RE = re.compile(r"^\s*([*†‡§]|\d{1,2}\s+[A-Z\u4e00-\u9fff])")
_EQ_NUM_TRAIL_RE = re.compile(r"\((\d+[a-z]?|[IVX]+)\)\s*$")
_HYPHEN_WRAP_RE = re.compile(r"([A-Za-z]{2,})-$")
_LOWER_CONT_RE = re.compile(r"^([a-z]{2,})")
_TERMINAL_PUNCT_RE = re.compile(r"[.?!:;。？！；：\"'”’)\]]\s*$")


def _sanitize_garbled_text(text: str) -> str:
    """Replace unrecoverable PUA / U+FFFD / ??? bursts with explicit [UNREADABLE] markers."""
    out = re.sub(r"[\uE000-\uF8FF\uFFFD]+", " [UNREADABLE: font_encoding_corrupted] ", text)
    out = re.sub(r"\(cid:\d+\)+", " [UNREADABLE: unmapped_cid_glyph] ", out)
    out = re.sub(r"\?{3,}", " [UNREADABLE: font_encoding_corrupted] ", out)
    return re.sub(r" {2,}", " ", out).strip()


def _extract_page_lines_pymupdf(
    page: Any,
    table_bboxes: list[list[float]],
) -> tuple[list[dict[str, Any]], list[tuple[float, float, float]]]:
    """Extract positioned lines and horizontal separator (left, right, y) coordinates using PyMuPDF."""
    raw = page.get_text("dict")
    lines_out: list[dict[str, Any]] = []
    h_rules_y: list[tuple[float, float, float]] = []

    try:
        for d in page.get_drawings():
            r = d.get("rect")
            if r is not None:
                w = float(r.x1 - r.x0)
                h = float(r.y1 - r.y0)
                if h <= 3.0 and 40.0 <= w <= 0.65 * float(page.rect.width):
                    h_rules_y.append((round(r.x0, 1), round(r.x1, 1), round(r.y0, 1)))
    except Exception:
        pass

    for blk in raw.get("blocks", []):
        if blk.get("type") != 0:
            continue
        for line in blk.get("lines", []):
            spans = line.get("spans", [])
            if not spans:
                continue
            ltext_raw = normalize_pdf_text("".join(sp.get("text", "") for sp in spans))
            if not ltext_raw.strip():
                continue
            lbbox = [round(float(v), 2) for v in line.get("bbox", [0, 0, 0, 0])]
            # Skip lines inside already-detected structured table regions (kept via table extractor)
            cx = 0.5 * (lbbox[0] + lbbox[2])
            cy = 0.5 * (lbbox[1] + lbbox[3])
            in_table = any(tb[0] - 2 <= cx <= tb[2] + 2 and tb[1] - 2 <= cy <= tb[3] + 2 for tb in table_bboxes)
            if in_table:
                continue

            sizes = [float(sp.get("size", 10.0)) for sp in spans if sp.get("text", "").strip()]
            fonts = [str(sp.get("font", "")) for sp in spans if sp.get("text", "").strip()]
            flags = [int(sp.get("flags", 0)) for sp in spans if sp.get("text", "").strip()]
            dom_size = round(statistics.median(sizes), 2) if sizes else 10.0
            is_bold = any("bold" in f.lower() or "hebo" in f.lower() or "medi" in f.lower() or (fl & 16) for f, fl in zip(fonts, flags))
            lines_out.append({
                "bbox": lbbox,
                "text": ltext_raw.strip(),
                "font_size": dom_size,
                "is_bold": is_bold,
                "spans": [
                    {
                        "text": normalize_pdf_text(sp.get("text", "")),
                        "bbox": [round(float(v), 2) for v in sp.get("bbox", lbbox)],
                        "size": round(float(sp.get("size", dom_size)), 2),
                        "font": str(sp.get("font", "")),
                        "flags": int(sp.get("flags", 0)),
                        "origin": [round(float(v), 2) for v in sp.get("origin", [lbbox[0], lbbox[3]])],
                    }
                    for sp in spans
                ],
            })

    # Merge same-baseline split fragments (e.g., formula sub/superscripts or right-aligned eq numbers on same line)
    lines_out.sort(key=lambda item: (round(item["bbox"][1] / 4.0), item["bbox"][0]))
    return lines_out, sorted(set(h_rules_y))


def _extract_page_lines_fallback(
    pdf_path: Path,
    page_idx: int,
    page_w: float,
    page_h: float,
    caps: dict[str, Any],
) -> list[dict[str, Any]]:
    """Fallback positioned line extractor via pdfplumber, poppler pdftohtml -xml, or pypdf."""
    if caps.get("python_modules", {}).get("pdfplumber"):
        import pdfplumber  # type: ignore

        with pdfplumber.open(str(pdf_path)) as pdf:
            page = pdf.pages[page_idx]
            words = page.extract_words(extra_attrs=["size", "fontname"]) or []
            # Sort by vertical row then X, and break line fragments whenever horizontal gap > 14 pt
            # so dual-column words at the same Y are NEVER fused across the central gutter!
            row_buckets: list[list[dict[str, Any]]] = []
            for w in sorted(words, key=lambda x: (round(float(x["top"]) / 3.5), float(x["x0"]))):
                if not row_buckets or abs(float(w["top"]) - float(row_buckets[-1][0]["top"])) > 4.5:
                    row_buckets.append([w])
                else:
                    row_buckets[-1].append(w)

            grouped: list[list[dict[str, Any]]] = []
            for row in row_buckets:
                row.sort(key=lambda x: float(x["x0"]))
                cur_seg = [row[0]]
                for w in row[1:]:
                    if float(w["x0"]) - float(cur_seg[-1]["x1"]) > 13.5:
                        grouped.append(cur_seg)
                        cur_seg = [w]
                    else:
                        cur_seg.append(w)
                grouped.append(cur_seg)

            lines = []
            for grp in grouped:
                x0 = min(float(x["x0"]) for x in grp)
                y0 = min(float(x["top"]) for x in grp)
                x1 = max(float(x["x1"]) for x in grp)
                y1 = max(float(x["bottom"]) for x in grp)
                sz = float(grp[0].get("size", 10.0))
                fn = str(grp[0].get("fontname", ""))
                txt = normalize_pdf_text(" ".join(str(x["text"]) for x in grp))
                lines.append({
                    "bbox": [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)],
                    "text": txt,
                    "font_size": round(sz, 2),
                    "is_bold": "bold" in fn.lower(),
                    "spans": [],
                    "has_geometry": True,
                })
            return lines

    pdftohtml = caps.get("cli_tools", {}).get("pdftohtml")
    if pdftohtml:
        proc = subprocess.run(
            [pdftohtml, "-xml", "-i", "-stdout", "-f", str(page_idx + 1), "-l", str(page_idx + 1), str(pdf_path)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode == 0 and proc.stdout:
            root = ET.fromstring(proc.stdout)
            page_elem = root.find(".//page")
            xml_w = float(page_elem.attrib.get("width", str(page_w))) if page_elem is not None else page_w
            xml_h = float(page_elem.attrib.get("height", str(page_h))) if page_elem is not None else page_h
            sx = page_w / max(1.0, xml_w)
            sy = page_h / max(1.0, xml_h)
            lines = []
            for elem in root.findall(".//text"):
                txt = normalize_pdf_text("".join(elem.itertext())).strip()
                if not txt:
                    continue
                top = float(elem.attrib.get("top", "0")) * sy
                left = float(elem.attrib.get("left", "0")) * sx
                w = float(elem.attrib.get("width", "100")) * sx
                h = float(elem.attrib.get("height", "12")) * sy
                lines.append({
                    "bbox": [round(left, 2), round(top, 2), round(left + w, 2), round(top + h, 2)],
                    "text": txt,
                    "font_size": round(h * 0.8, 2),
                    "is_bold": elem.find("b") is not None,
                    "spans": [],
                    "has_geometry": True,
                })
            return lines

    if caps.get("python_modules", {}).get("pypdf"):
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(str(pdf_path))
        raw_txt = normalize_pdf_text(reader.pages[page_idx].extract_text() or "")
        lines = []
        for i, ln in enumerate(raw_txt.splitlines()):
            if ln.strip():
                lines.append({
                    "bbox": [0.0, 0.0, round(page_w, 2), round(page_h, 2)],
                    "text": ln.strip(),
                    "font_size": 10.0,
                    "is_bold": False,
                    "spans": [],
                    "has_geometry": False,
                })
        return lines

    return []


def detect_column_gutters(lines: list[dict[str, Any]], page_width: float) -> list[tuple[float, float]]:
    """Find vertical whitespace gutters using horizontal 1-pt occupancy projection on non-wide lines."""
    if len(lines) < 4 or page_width < 200:
        return []

    x_min = min(ln["bbox"][0] for ln in lines)
    x_max = max(ln["bbox"][2] for ln in lines)
    content_w = x_max - x_min
    if content_w < 180:
        return []

    narrow_lines = [
        ln for ln in lines
        if (ln["bbox"][2] - ln["bbox"][0]) <= 0.56 * content_w and len(ln["text"]) >= 8
    ]
    if len(narrow_lines) < 4:
        return []

    w_int = max(4, int(max(page_width, x_max)) + 3)
    occ = [0] * w_int
    for ln in narrow_lines:
        if ln.get("has_geometry") is False:
            continue
        a = max(0, min(w_int - 1, int(ln["bbox"][0])))
        b = max(a, min(w_int - 1, int(ln["bbox"][2])))
        for x in range(a, b + 1):
            occ[x] += 1

    # Candidate low-occupancy valleys inside central [x_min + 0.22*W, x_max - 0.22*W].
    # Allow up to valley_max straddling short lines (e.g. centered figure labels or centered author lines).
    search_lo = int(x_min + 0.22 * content_w)
    search_hi = int(x_max - 0.22 * content_w)
    if search_hi <= search_lo + 10:
        return []

    peak_occ = max(occ[int(x_min) : int(x_max) + 1] or [0])
    valley_max = max(1, int(0.15 * peak_occ)) if peak_occ >= 5 else 0

    gaps: list[tuple[int, int]] = []
    cur_start: int | None = None
    for x in range(search_lo, search_hi + 1):
        if occ[x] <= valley_max:
            if cur_start is None:
                cur_start = x
        else:
            if cur_start is not None and (x - cur_start) >= 10:
                gaps.append((cur_start, x))
            cur_start = None
    if cur_start is not None and (search_hi - cur_start) >= 10:
        gaps.append((cur_start, search_hi))

    valid_gutters: list[tuple[float, float]] = []
    for g0, g1 in gaps:
        left_support = sum(1 for ln in narrow_lines if ln["bbox"][2] <= g0 + 4)
        right_support = sum(1 for ln in narrow_lines if ln["bbox"][0] >= g1 - 4)
        if left_support >= 2 and right_support >= 2:
            valid_gutters.append((float(g0), float(g1)))

    # Keep at most 2 strongest gutters (supporting up to 3-column layouts)
    valid_gutters.sort(key=lambda g: g[1] - g[0], reverse=True)
    selected = sorted(valid_gutters[:2], key=lambda g: g[0])
    return selected


def _assign_column(bbox: list[float], gutters: list[tuple[float, float]]) -> int:
    """Return 0 for full-width spanning lines crossing a gutter, else 1-based column index."""
    if not gutters:
        return 1
    for g0, g1 in gutters:
        if bbox[0] < g0 - 6.0 and bbox[2] > g1 + 6.0:
            return 0
    cx = 0.5 * (bbox[0] + bbox[2])
    col = 1
    for g0, g1 in gutters:
        if cx > 0.5 * (g0 + g1):
            col += 1
    return col


def _segment_columns(lines: list[dict[str, Any]], width: float, body: float) -> int:
    """Re-estimate gutters on each side of a visually independent section heading."""
    lines.sort(key=lambda ln: (ln["bbox"][1], ln["bbox"][0]))
    if not lines:
        return 1
    breaks = []
    # A central third column may also be centered. Require heading typography
    # AND vertical isolation from all neighboring columns at the heading.
    for idx, ln in enumerate(lines):
        x0, y0, x1, y1 = ln["bbox"]
        title = ln["text"].strip()
        heading = (ln["is_bold"] or ln["font_size"] >= body * 1.12 or
                   bool(_CANONICAL_HEADING_RE.match(title)))
        if not (heading and ln.get("has_geometry", True) and 1 <= len(title) <= 110):
            continue
        if not (x0 < width / 2 < x1 and (abs(x0+x1-width) < width * .14 or x1-x0 >= width*.62)):
            continue
        if any(min(y1, b["bbox"][3]) - max(y0, b["bbox"][1]) > .24 * body
               for b in lines if b is not ln):
            continue
        breaks.append(idx)
    # A page consisting of ordinary centered single-column headers stays intact.
    cuts = [-1, *breaks, len(lines)]
    bands = [lines[a+1:b] for a,b in zip(cuts, cuts[1:])]
    inferred = [detect_column_gutters(group, width) for group in bands]
    if not any(inferred):
        bands, inferred, breaks = [lines], [detect_column_gutters(lines,width)], []
    for idx in breaks:
        lines[idx]["_col"] = 0
    for group, gutters in zip(bands, inferred):
        for ln in group:
            ln["_col"] = _assign_column(ln["bbox"], gutters)
    return 1 + max(map(len, inferred))


def _join_lines_dehyphenate(lines: list[dict[str, Any]]) -> tuple[str, list[str]]:
    """Join wrapped lines within a block, conservatively removing end-of-line soft wraps."""
    raw_texts = [ln["text"].strip() for ln in lines if ln["text"].strip()]
    if not raw_texts:
        return "", []
    acc = raw_texts[0]
    for nxt in raw_texts[1:]:
        m_prev = _HYPHEN_WRAP_RE.search(acc)
        m_next = _LOWER_CONT_RE.match(nxt)
        if m_prev and m_next:
            prefix_word = m_prev.group(1).lower()
            # Preserve common compound prefixes like non-, multi-, cross-, two-, gas-, self-, co-, pre-
            if prefix_word not in {"co", "non", "multi", "cross", "two", "three", "single", "dual", "gas", "self", "pre", "post", "sub", "semi", "anti", "inter", "intra"}:
                acc = acc[:-1] + nxt
            else:
                acc += nxt
            continue
        acc = acc + " " + nxt
    return acc, raw_texts


def _group_column_lines_into_blocks(
    col_lines: list[dict[str, Any]],
    column_idx: int,
    body_median_size: float,
    page_num: int,
    in_references: list[bool],
) -> list[dict[str, Any]]:
    """Group vertically sequential lines inside a single column or spanning band into typed blocks."""
    if not col_lines:
        return []
    col_lines = sorted(col_lines, key=lambda ln: (ln["bbox"][1], ln["bbox"][0]))

    blocks: list[dict[str, Any]] = []
    cur_lines: list[dict[str, Any]] = []
    cur_kind: str = "paragraph"

    def flush() -> None:
        nonlocal cur_lines, cur_kind
        if not cur_lines:
            return
        x0 = min(l["bbox"][0] for l in cur_lines)
        y0 = min(l["bbox"][1] for l in cur_lines)
        x1 = max(l["bbox"][2] for l in cur_lines)
        y1 = max(l["bbox"][3] for l in cur_lines)
        if cur_kind == "reference":
            joined = "\n".join(l["text"].strip() for l in cur_lines)
            raw_lines = [l["text"].strip() for l in cur_lines]
        else:
            joined, raw_lines = _join_lines_dehyphenate(cur_lines)

        g_cnt, g_reasons = count_garbled_chars(joined)
        warnings: list[str] = []
        btype = cur_kind
        conf = 0.96
        display_text = joined
        if g_cnt > 0:
            warnings.append("font_encoding_corrupted:" + ",".join(g_reasons))
            display_text = _sanitize_garbled_text(joined)
            conf = 0.45
            if g_cnt / max(1, len(joined)) >= 0.15:
                btype = "garbled_text"

        heading_level = None
        if btype == "section_heading":
            m_num = re.match(r"^\s*(\d+(?:\.\d+)*)", display_text)
            if m_num:
                heading_level = min(4, m_num.group(1).count(".") + 1)
            else:
                heading_level = 1

        blocks.append({
            "block_type": btype,
            "heading_level": heading_level,
            "column": column_idx,
            "bbox": [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)],
            "text": display_text,
            "raw_text": joined,
            "raw_lines": raw_lines,
            "font_size": round(statistics.median(l["font_size"] for l in cur_lines), 2),
            "garble_count": g_cnt,
            "confidence": conf,
            "warnings": warnings,
        })
        cur_lines = []

    for idx, ln in enumerate(col_lines):
        txt = ln["text"].strip()
        sz = ln["font_size"]
        bold = ln["is_bold"]

        # Classify line cue
        is_title = (page_num == 1 and column_idx in (0, 1) and ln["bbox"][1] < 130.0 and sz >= body_median_size * 1.32)
        is_caption = bool(_CAPTION_RE.match(txt))
        is_abs = bool(_ABSTRACT_PREFIX_RE.match(txt))
        is_heading = (
            not is_title
            and not is_caption
            and len(txt) <= 110
            and (
                bool(_CANONICAL_HEADING_RE.match(txt))
                or (bool(_NUMBERED_HEADING_RE.match(txt)) and (bold or sz >= body_median_size * 1.04))
                or (bold and sz >= body_median_size * 1.08 and len(txt) <= 75 and not txt.endswith("."))
            )
        )

        if is_heading and re.search(r"\b(References|Bibliography|参考文献)\b", txt, re.IGNORECASE):
            flush()
            cur_kind = "section_heading"
            cur_lines = [ln]
            flush()
            in_references[0] = True
            continue
        elif is_heading:
            in_references[0] = False

        if is_title:
            flush()
            cur_kind = "title"
            cur_lines = [ln]
            flush()
            continue

        if is_heading:
            flush()
            cur_kind = "section_heading"
            cur_lines = [ln]
            flush()
            continue

        if is_abs:
            flush()
            cur_kind = "abstract"
            cur_lines = [ln]
            continue

        if is_caption:
            flush()
            cur_kind = "table_caption" if txt.lower().startswith(("table", "tbl")) else "figure_caption"
            cur_lines = [ln]
            continue

        if in_references[0]:
            if cur_kind != "reference":
                flush()
                cur_kind = "reference"
            elif re.match(r"^\s*(\[\d+\]|\d+\.\s+[A-Z])", txt) and cur_lines:
                flush()
                cur_kind = "reference"
            cur_lines.append(ln)
            continue

        # Continuation within current open paragraph/abstract/caption vs new paragraph
        if cur_lines:
            prev_ln = cur_lines[-1]
            v_gap = ln["bbox"][1] - prev_ln["bbox"][3]
            line_h = max(8.0, prev_ln["bbox"][3] - prev_ln["bbox"][1])
            font_jump = abs(sz - prev_ln["font_size"]) > 1.3
            if v_gap > 0.85 * line_h or font_jump:
                flush()
                cur_kind = "paragraph"
        else:
            cur_kind = "paragraph"

        # Heuristic for author/affiliation lines right under Title on Page 1
        if (
            page_num == 1
            and ln["bbox"][1] < 115.0
            and blocks
            and len(blocks) <= 3
            and blocks[-1]["block_type"] in ("title", "authors")
            and (ln["bbox"][1] - blocks[-1]["bbox"][3]) <= 22.0
            and not is_abs
            and not re.match(r"^\s*\d+\.\s+[A-Z]", txt)
            and not txt.endswith(".")
            and len(txt) < 95
        ):
            flush()
            cur_kind = "authors"
            cur_lines = [ln]
            flush()
            continue

        cur_lines.append(ln)

    flush()
    return blocks


def extract_document_layout(
    pdf_path: str | Path,
    profile: dict[str, Any],
    table_bboxes_by_page: dict[int, list[list[float]]] | None = None,
    equation_bboxes_by_page: dict[int, list[list[float]]] | None = None,
    caps: dict[str, Any] | None = None,
    doc_prefix: str = "d1",
) -> dict[str, Any]:
    """Reconstruct ordered blocks, section tree, headers/footers, footnotes, and continuations."""
    path = Path(pdf_path)
    if profile.get("locked") or not profile.get("exists"):
        return {
            "doc_id": profile.get("doc_id", path.stem),
            "blocks": [],
            "headers_footers": [],
            "footnotes": [],
            "section_tree": [],
            "continuations": [],
            "reading_order_markdown": "",
        }

    fitz = get_pymupdf()
    doc = fitz.open(path) if fitz is not None else None
    if doc is not None and getattr(doc, "needs_pass", False):
        doc.authenticate("")

    doc_id = profile["doc_id"]
    rep_headers = set(profile.get("repeating_header_patterns", []))
    rep_footers = set(profile.get("repeating_footer_patterns", []))
    backend_name = "pymupdf:xy_cut" if doc is not None else f"{profile.get('backend', 'fallback')}:xy_cut"

    all_blocks: list[dict[str, Any]] = []
    headers_footers: list[dict[str, Any]] = []
    footnotes_all: list[dict[str, Any]] = []
    in_references = [False]

    for pinfo in profile.get("pages", []):
        p_idx = int(pinfo["pdf_page_index"])
        p_num = int(pinfo["page"])
        printed_label = pinfo.get("printed_page_label")
        page_w = float(pinfo.get("width", 595.0))
        page_h = float(pinfo.get("height", 842.0))

        t_boxes = (table_bboxes_by_page or {}).get(p_num, [])
        eq_boxes = (equation_bboxes_by_page or {}).get(p_num, [])
        skip_boxes = list(t_boxes) + list(eq_boxes)

        if doc is not None:
            raw_lines, h_rules_y = _extract_page_lines_pymupdf(doc[p_idx], skip_boxes)
        else:
            raw_lines = _extract_page_lines_fallback(path, p_idx, page_w, page_h, caps or {})
            h_rules_y = []

        # Determine median body font size
        all_sizes = [ln["font_size"] for ln in raw_lines if len(ln["text"]) >= 15]
        body_median = statistics.median(all_sizes) if all_sizes else 9.5

        # 1. Separate running headers & footers
        body_candidates: list[dict[str, Any]] = []
        for ln in raw_lines:
            y0, y1 = ln["bbox"][1], ln["bbox"][3]
            norm = normalize_running_band(ln["text"])
            is_top_header = y1 <= 0.095 * page_h and (norm in rep_headers or extract_standalone_page_label(ln["text"]) is not None)
            is_bot_footer = y0 >= 0.905 * page_h and (norm in rep_footers or extract_standalone_page_label(ln["text"]) is not None)
            if is_top_header or is_bot_footer:
                hf_type = "header" if is_top_header else "footer"
                headers_footers.append({
                    "doc_id": doc_id,
                    "block_id": f"{doc_prefix}_p{p_num}_{hf_type}_{len(headers_footers) + 1:02d}",
                    "block_type": hf_type,
                    "page": p_num,
                    "pdf_page_index": p_idx,
                    "printed_page_label": printed_label,
                    "column": 0,
                    "bbox": ln["bbox"],
                    "text": ln["text"],
                    "extractor": backend_name,
                    "confidence": 0.99,
                    "warnings": [],
                })
            else:
                body_candidates.append(ln)

        # Scope a short rule to the lines it actually heads. Keep each note in
        # its original column and split vertically before joining text.
        main_lines = []
        groups = []
        lanes = detect_column_gutters(body_candidates, page_w)
        tails = {}
        for ln in sorted(body_candidates, key=lambda x: (x["bbox"][1], x["bbox"][0])):
            x0, y0, x1, y1 = ln["bbox"]
            col = _assign_column(ln["bbox"], lanes)
            small = ln["font_size"] <= body_median * .91
            marker = bool(_FOOTNOTE_MARKER_RE.match(ln["text"]))
            # A table border or a running divider is not enough to classify body text.
            rule = any(0.76 * page_h <= ry and -1 <= y0 - ry <= 2.8 * body_median
                       and min(x1, rx) - max(x0, lx) >= min(18, (x1 - x0) * .45)
                       and lx - 16 <= x0 <= rx + 2
                       for lx, rx, ry in h_rules_y)
            last = tails.get(col)
            if last and not marker and small:
                prev = last[-1]
                delta = y0 - prev["bbox"][3]
                indent = x0 - last[0]["bbox"][0]
                if (-.4 * body_median <= delta <= .85 * body_median
                        and -18 <= indent <= 36 and abs(prev["font_size"] - ln["font_size"]) <= 1.6):
                    last.append(ln)
                    continue
            if (rule and (small or marker)) or (y0 >= .84*page_h and small and marker):
                group = [ln]
                groups.append((col, group, rule, marker))
                tails[col] = group
            else:
                tails.pop(col, None)
                main_lines.append(ln)
        for col, group, rule, marker in sorted(groups, key=lambda x:(x[0], x[1][0]["bbox"][1])):
            txt, raw = _join_lines_dehyphenate(group)
            footnotes_all.append({
                "doc_id": doc_id, "block_id": f"{doc_prefix}_p{p_num}_fn_{len(footnotes_all) + 1:02d}",
                "block_type":"footnote", "page":p_num, "pdf_page_index":p_idx,
                "printed_page_label":printed_label, "column":col,
                "bbox":[fn(line["bbox"][i] for line in group) for i,fn in enumerate((min,min,max,max))],
                "text":txt, "raw_lines":raw, "extractor":backend_name,
                "confidence":.96 if marker and rule else .8,
                "footnote_signals":{"local_rule":rule,"leading_marker":marker,"lines":len(group)},
                "warnings":[] if marker and rule else ["verify_footnote_boundary"]
            })

        # 3. Gutter projection + horizontal band partitioning around spanning lines
        num_cols = _segment_columns(main_lines, page_w, body_median)
        bands: list[tuple[str, list[dict[str, Any]]]] = []
        for ln in main_lines:
            bkind = "span" if ln["_col"] == 0 else "cols"
            if not bands or bands[-1][0] != bkind:
                bands.append((bkind, [ln]))
            else:
                bands[-1][1].append(ln)

        page_blocks: list[dict[str, Any]] = []
        for bkind, blines in bands:
            if bkind == "span":
                page_blocks.extend(_group_column_lines_into_blocks(blines, 0, body_median, p_num, in_references))
            else:
                for c_idx in range(1, num_cols + 1):
                    c_lines = [l for l in blines if l["_col"] == c_idx]
                    page_blocks.extend(_group_column_lines_into_blocks(c_lines, c_idx, body_median, p_num, in_references))

        # Assign stable document-namespaced block IDs and attach page provenance
        for b_i, blk in enumerate(page_blocks, start=1):
            blk["doc_id"] = doc_id
            blk["block_id"] = f"{doc_prefix}_p{p_num}_b{b_i:03d}"
            blk["page"] = p_num
            blk["pdf_page_index"] = p_idx
            blk["printed_page_label"] = printed_label
            blk["extractor"] = backend_name
            all_blocks.append(blk)

        # Append page footnotes after page body blocks so nothing is omitted from evidence
        for fn_blk in [f for f in footnotes_all if f["page"] == p_num]:
            all_blocks.append(fn_blk)

    if doc is not None:
        doc.close()

    # 4. Link cross-column and cross-page paragraph continuations (skipping floating captions/footnotes)
    prose_indices = [
        i for i, b in enumerate(all_blocks)
        if b["block_type"] in ("paragraph", "section_heading", "reference", "abstract")
        and not re.match(r"^\[(?:spanning )?(?:diagram|image|figure|table|graphic)\b", b.get("text",""), re.I)
    ]
    continuations: list[dict[str, Any]] = []
    for pos in range(len(prose_indices) - 1):
        i_cur = prose_indices[pos]
        i_nxt = prose_indices[pos + 1]
        b_cur = all_blocks[i_cur]
        b_nxt = all_blocks[i_nxt]
        if b_cur["block_type"] != "paragraph" or b_nxt["block_type"] != "paragraph":
            continue
        across_boundary = (b_cur["page"] != b_nxt["page"]) or (b_cur["column"] != b_nxt["column"])
        if not across_boundary or b_nxt["page"] - b_cur["page"] > 1:
            continue
        cur_txt = b_cur["text"].strip()
        nxt_txt = b_nxt["text"].strip()
        if not cur_txt or not nxt_txt:
            continue
        if not _TERMINAL_PUNCT_RE.search(cur_txt) and re.match(r"^[a-z0-9(\[]", nxt_txt):
            link = {
                "from_block_id": b_cur["block_id"],
                "to_block_id": b_nxt["block_id"],
                "from_page": b_cur["page"],
                "to_page": b_nxt["page"],
                "from_column": b_cur["column"],
                "to_column": b_nxt["column"],
                "boundary_type": "cross_page" if b_cur["page"] != b_nxt["page"] else "cross_column",
                "stitched_preview": (cur_txt[-60:] + " " + nxt_txt[:60]).strip(),
            }
            continuations.append(link)
            b_cur["continues_to"] = b_nxt["block_id"]
            b_nxt["continued_from"] = b_cur["block_id"]

    # 5. Build section hierarchy outline
    section_tree = [
        {
            "block_id": b["block_id"],
            "level": b.get("heading_level") or 1,
            "title": b["text"],
            "page": b["page"],
            "printed_page_label": b["printed_page_label"],
            "bbox": b["bbox"],
        }
        for b in all_blocks
        if b["block_type"] in ("title", "section_heading")
    ]

    # 6. Render audit-annotated Markdown reading stream
    md_lines: list[str] = []
    for b in all_blocks:
        loc = f"[p.{b['page']}" + (f" / label:{b['printed_page_label']}" if b.get("printed_page_label") else "") + f" | {b['block_id']}]"
        bt = b["block_type"]
        if bt == "title":
            md_lines.append(f"# {b['text']}  <!-- {loc} -->\n")
        elif bt == "authors":
            md_lines.append(f"*{b['text']}*  <!-- {loc} -->\n")
        elif bt == "abstract":
            md_lines.append(f"> **{b['text']}**  <!-- {loc} -->\n")
        elif bt == "section_heading":
            lvl = "#" * min(6, (b.get("heading_level") or 1) + 1)
            md_lines.append(f"{lvl} {b['text']}  <!-- {loc} -->\n")
        elif bt in ("figure_caption", "table_caption"):
            md_lines.append(f"*[{bt}]* {b['text']}  <!-- {loc} -->\n")
        elif bt == "footnote":
            md_lines.append(f"[^fn-{b['block_id']}]: {b['text']}  <!-- {loc} -->\n")
        else:
            cont_note = f" *(continues -> {b['continues_to']})*" if b.get("continues_to") else ""
            md_lines.append(f"{b['text']}{cont_note}  <!-- {loc} -->\n")

    return {
        "doc_id": doc_id,
        "blocks": all_blocks,
        "headers_footers": headers_footers,
        "footnotes": footnotes_all,
        "section_tree": section_tree,
        "continuations": continuations,
        "reading_order_markdown": "\n".join(md_lines),
    }
