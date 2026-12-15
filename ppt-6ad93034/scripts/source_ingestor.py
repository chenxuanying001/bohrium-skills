#!/usr/bin/env python3
"""Scientific Paper (2-Column/Rotated PDF + Tables + OCR), A1-Indexed XLSX/CSV, and PPTX Inspector (v4.0).

Key v4.0 capabilities (closing Codex v3 P0.2 & P0.3):
1. Column-Aware PDF Reading Order, Vector Table Extraction & OCR Integration:
   - Detects two-column academic page layouts vs full-width spanning blocks so left/right columns never interleave.
   - Extracts structured PDF tables via PyMuPDF `page.find_tables()` with header, row/col, and `bbox_pt` provenance.
   - Runs `pdftotext` or `tesseract` OCR on empty or low-text pages and routes recovered lines through caption,
     section, and numeric-fact indexing.
2. Physical A1-Addressed Multi-Sheet `.xlsx` / `.csv` / `.tsv` / `.json` Loader:
   - Resolves real workbook sheet names via `xl/workbook.xml` + `xl/_rels/workbook.xml.rels`.
   - Preserves exact physical Excel row numbers and A1 cell coordinates (`SheetName!C14`), supports shared strings,
     inline strings (`t="inlineStr"`), sparse rows (`c/@r`), duplicate headers, and flags formulas missing cached
     values (`uncached_formula`).
   - Exposes `load_tabular_dataset()` for shared use by `figure_pipeline.py` (including A1 range slicing).
3. Compact Inventory + Non-Duplicated Serialization:
   - Avoids duplicating massive `full_text` or repeated layout trees in `compact_inventory.json`; `main()` returns
     non-zero exit code when requested inputs are missing or fail extraction.
4. Deep PPTX Native Object Inspection (`inspect_pptx`):
   - Captures persistent `slide_id`, shape rotation, crop, merged-cell topology (`merge_spans`), native charts +
     categories/values + embedded workbook SHA-256, SmartArt (`diagrams/`), internal slide hyperlinks, hidden-slide
     flags (`is_hidden`), and notes text + notes graphics count.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Any

EMU_PER_PT = 12700

NUMERIC_FACT_RE = re.compile(
    r"(?:(?P<var>[A-Za-z][A-Za-z0-9_]{0,10})\s*(?P<cmp>[<>≤≥=]{1,2})\s*|(?P<cmp_only><=|>=|[<>≤≥])\s*)?"
    r"(?<![A-Za-z0-9_./\-−])"
    r"(?P<num>[+\-−]?(?:\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)(?:[eE][+\-−]?\d+)?(?:/\d+(?:\.\d+)?)?)"
    r"(?P<tol>\s*(?:±|\+/-)\s*(?P<tol_num>(?:\d+(?:\.\d+)?|\.\d+)))?"
    r"(?P<unit>\s*(?:(?i:percentage\s+points?)|个百分点|kcal/mol|mg/L|mmol/L|mol/L|mL|mAh/g|MPa|kPa|GPa|Pa|kJ/mol|µm|µs|µM|GB/s|MB/s|m/s|mm/s|%|‰|pp|×|(?<=\d)x(?![A-Za-z])|\sx(?![A-Za-z])|ms|μs|us|ns|s|min|h|Hz|kHz|MHz|GHz|GB|MB|KB|TB|dB|nm|μm|um|mm|cm|m|km|mg|g|kg|mol|mmol|μM|uM|mM|K|°C|V|mV|W|mW|J|eV|fps|FLOPs|GFLOPs|TFLOPs|params)(?![A-Za-z0-9_]))?"
)

CAPTION_RE = re.compile(
    r"^\s*((?:Fig(?:ure)?\.?|Table|Tab\.?|图|表)\s*[0-9A-Za-z.\-]+)\s*[:：.\-–—]?\s*(.*)$",
    re.IGNORECASE,
)

HEADING_MD_RE = re.compile(r"^(#{1,4})\s+(.+)$")
HEADING_NUM_RE = re.compile(r"^(\d+(?:\.\d+){0,2})\s+([A-Z\u4e00-\u9fff].{1,90})$")
HEADING_TEX_RE = re.compile(r"\\(?:sub)*section\*?\{([^}]+)\}")
A1_REF_RE = re.compile(r"^([A-Za-z]+)(\d+)$")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def emu_to_pt(val: int | float | None) -> float:
    if val is None:
        return 0.0
    return round(float(val) / EMU_PER_PT, 2)


def col_idx_to_letters(idx_0: int) -> str:
    n = idx_0 + 1
    chars: list[str] = []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(ord("A") + rem))
    return "".join(reversed(chars))


def col_letters_to_idx(letters: str) -> int:
    val = 0
    for ch in letters.upper():
        if "A" <= ch <= "Z":
            val = val * 26 + (ord(ch) - ord("A") + 1)
    return max(0, val - 1)


def parse_a1_coord(a1: str) -> tuple[int, int] | None:
    """Return `(row_1based, col_0based)` from an A1 coordinate like `'C14'`."""
    m = A1_REF_RE.match(a1.strip().replace("$", ""))
    if not m:
        return None
    return int(m.group(2)), col_letters_to_idx(m.group(1))


def normalize_unit_token(u: str) -> str:
    uc = re.sub(r"\s+", " ", u.strip())
    if uc in {"×", "x", "X"}:
        return "x"
    uc = uc.replace("µ", "μ")
    if uc.lower() in {"percentage point", "percentage points", "个百分点"}:
        return "pp"
    if uc in {"μm", "um"}:
        return "um"
    if uc in {"μM", "uM"}:
        return "uM"
    if uc in {"μs", "us"}:
        return "us"
    return uc


def normalize_comparator(cmp_str: str) -> str:
    c = cmp_str.strip()
    return {"≤": "<=", "≥": ">=", "==": "="}.get(c, c)


def _infer_unit_from_header(col_name: str) -> str:
    cl = col_name.lower()
    m_paren = re.search(r"\((%|ms|s|gb|mb|db|pp|fps|hz|khz|mhz|ghz|nm|mm|μm|um)\)", cl)
    if m_paren:
        return normalize_unit_token({"gb":"GB", "mb":"MB", "db":"dB", "hz":"Hz", "khz":"kHz", "mhz":"MHz", "ghz":"GHz"}.get(m_paren.group(1), m_paren.group(1)))
    if re.search(r"percentage\s+points?|个百分点|(?:^|[\s_(])pp\b", cl):
        return "pp"
    if "%" in cl or "percent" in cl or "accuracy" in cl or cl.endswith("_acc"):
        return "%"
    for suffix, u_tok in (("_ms", "ms"), ("_gb", "GB"), ("_mb", "MB"), ("_db", "dB"), ("_sec", "s"), ("_s", "s"), ("_pp", "pp")):
        if cl.endswith(suffix):
            return u_tok
    return ""


def extract_numeric_tokens(
    text: str,
    source_id: str,
    locator: str,
    inferred_unit: str = "",
    row_label: str = "",
    col_header: str = "",
    sheet_name: str = "",
    cell_a1: str = "",
) -> list[dict[str, Any]]:
    """Extract typed, locator-bound numeric claims preserving signs, comparators, ratios, and paired tolerances."""
    facts: list[dict[str, Any]] = []
    if not text:
        return facts
    # Remove inline markup boundaries only for measurement parsing. Source text, line
    # locators and quoted evidence stay unmodified in the source inventory.
    text = re.sub(r"(\x60{1,2}|\*{2})([^\n]*?)\1", r"\2", text)
    text = text.replace("％", "%").replace("＋", "+").replace("－", "-").replace("−", "-")
    for m in NUMERIC_FACT_RE.finditer(text):
        raw_num = m.group("num").replace("−", "-")
        var_name = (m.group("var") or "").strip()
        cmp_tok = normalize_comparator(m.group("cmp") or m.group("cmp_only") or "")
        tol = (m.group("tol") or "").strip()
        tol_num = (m.group("tol_num") or "").strip()
        raw_unit = (m.group("unit") or "").strip()
        unit = normalize_unit_token(raw_unit) or inferred_unit

        clean_num = raw_num.replace(",", "")
        explicit_sign = "+" if clean_num.startswith("+") else ("-" if clean_num.startswith("-") else "")

        is_ratio = "/" in clean_num
        if is_ratio:
            num_part, den_part = clean_num.split("/", 1)
            try:
                val = float(num_part) / float(den_part) if float(den_part) != 0 else float(num_part)
            except ValueError:
                continue
            decimal_places = 0
        else:
            if clean_num.startswith("."):
                clean_num = "0" + clean_num
            elif clean_num.startswith("-."):
                clean_num = "-0" + clean_num[1:]
            elif clean_num.startswith("+."):
                clean_num = "+0" + clean_num[1:]
            try:
                val = float(clean_num)
            except ValueError:
                continue
            mantissa = clean_num.split("e")[0].split("E")[0]
            decimal_places = len(mantissa.split(".")[1]) if "." in mantissa else 0

        start = max(0, m.start() - 45)
        end = min(len(text), m.end() + 45)
        ctx = re.sub(r"\s+", " ", text[start:end]).strip()

        rec: dict[str, Any] = {
            "raw_number": raw_num,
            "normalized_number": clean_num,
            "float_value": val,
            "decimal_places": decimal_places,
            "explicit_sign": explicit_sign,
            "is_ratio": is_ratio,
            "variable": var_name,
            "comparator": cmp_tok,
            "tolerance": tol,
            "tolerance_number": tol_num,
            "unit": unit,
            "unit_inferred_from_header": bool(not raw_unit and inferred_unit),
            "sheet_name": sheet_name,
            "cell_a1": cell_a1,
            "row_label": row_label,
            "column_header": col_header,
            "source_id": source_id,
            "locator": locator,
            "context": ctx,
        }
        facts.append(rec)
    return facts


def _sort_pdf_blocks_column_aware(text_blocks: list[Any], page_width: float) -> list[Any]:
    """Order PDF text blocks respecting full-width spanning bands and left/right two-column regions."""
    if len(text_blocks) <= 2:
        return sorted(text_blocks, key=lambda b: (float(b[1]), float(b[0])))

    mid_x = page_width * 0.5
    left_cnt = sum(1 for b in text_blocks if float(b[2]) <= mid_x + 18 and (float(b[2]) - float(b[0])) < page_width * 0.56)
    right_cnt = sum(1 for b in text_blocks if float(b[0]) >= mid_x - 18 and (float(b[2]) - float(b[0])) < page_width * 0.56)
    is_two_col = (left_cnt >= 2 and right_cnt >= 2)

    if not is_two_col:
        return sorted(text_blocks, key=lambda b: (round(float(b[1]) / 8.0), float(b[0])))

    # Partition sequence between full-width spanning blocks (titles, wide figures/tables)
    spanning = sorted(
        [b for b in text_blocks if (float(b[2]) - float(b[0])) >= page_width * 0.56 or (float(b[0]) < mid_x - 24 and float(b[2]) > mid_x + 24)],
        key=lambda b: float(b[1]),
    )
    col_blocks = [b for b in text_blocks if b not in spanning]

    ordered: list[Any] = []
    prev_y = -1e9
    for sp in spanning:
        sp_y = float(sp[1])
        band = [b for b in col_blocks if prev_y <= float(b[1]) < sp_y]
        left_b = sorted([b for b in band if (float(b[0]) + float(b[2])) * 0.5 < mid_x], key=lambda b: float(b[1]))
        right_b = sorted([b for b in band if (float(b[0]) + float(b[2])) * 0.5 >= mid_x], key=lambda b: float(b[1]))
        ordered.extend(left_b)
        ordered.extend(right_b)
        ordered.append(sp)
        prev_y = sp_y

    tail = [b for b in col_blocks if float(b[1]) >= prev_y]
    ordered.extend(sorted([b for b in tail if (float(b[0]) + float(b[2])) * 0.5 < mid_x], key=lambda b: float(b[1])))
    ordered.extend(sorted([b for b in tail if (float(b[0]) + float(b[2])) * 0.5 >= mid_x], key=lambda b: float(b[1])))
    return ordered


def _ocr_or_pdftotext_page(pdf_path: Path, page_obj: Any, page_num: int) -> tuple[str, str]:
    pdftotext_bin = shutil.which("pdftotext")
    if pdftotext_bin:
        try:
            proc = subprocess.run(
                [pdftotext_bin, "-f", str(page_num), "-l", str(page_num), "-layout", str(pdf_path), "-"],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout, "pdftotext_fallback"
        except Exception:
            pass

    tesseract_bin = shutil.which("tesseract")
    if tesseract_bin:
        import tempfile

        try:
            with tempfile.TemporaryDirectory(prefix="pdf_ocr_") as td:
                img_p = Path(td) / "page.png"
                pix = page_obj.get_pixmap(dpi=200, alpha=False)
                pix.save(str(img_p))
                proc = subprocess.run(
                    [tesseract_bin, str(img_p), "stdout"],
                    capture_output=True,
                    text=True,
                    timeout=35,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    return proc.stdout, "tesseract_ocr_fallback"
        except Exception:
            pass
    return "", "empty_unrecoverable"


def parse_pdf_source(pdf_path: Path, source_id: str, extract_figures_dir: Path | None = None) -> dict[str, Any]:
    """Parse PDF with 2-column reading order, vector/ruled table extraction, rotated-page normalization, and OCR."""
    try:
        import pymupdf as fitz  # type: ignore
    except ImportError:
        import fitz  # type: ignore

    doc = fitz.open(str(pdf_path))
    pages_out: list[dict[str, Any]] = []
    sections: list[dict[str, Any]] = []
    captions: list[dict[str, Any]] = []
    pdf_tables: list[dict[str, Any]] = []
    extracted_images: list[dict[str, Any]] = []
    facts: list[dict[str, Any]] = []
    uncertainties: list[dict[str, Any]] = []

    if extract_figures_dir:
        extract_figures_dir.mkdir(parents=True, exist_ok=True)

    for page_idx in range(len(doc)):
        page = doc[page_idx]
        page_num = page_idx + 1
        page_rect = page.rect  # Visual unrotated display coordinate frame in PyMuPDF
        locator = f"{source_id}#page={page_num}"
        extraction_method = "pymupdf_column_aware"

        blocks = page.get_text("blocks") or []
        raw_text_blocks = [b for b in blocks if len(b) >= 7 and b[6] == 0 and str(b[4]).strip()]
        text_blocks = _sort_pdf_blocks_column_aware(raw_text_blocks, float(page_rect.width))
        text = "\n".join(str(b[4]).strip() for b in text_blocks)

        # Trigger OCR/pdftotext recovery on empty or near-empty scanned pages (< 20 chars with images present)
        if len(text.strip()) < 20 and (not text.strip() or len(page.get_images(full=True)) > 0):
            rec_text, rec_method = _ocr_or_pdftotext_page(pdf_path, page, page_num)
            if len(rec_text.strip()) > len(text.strip()):
                text = rec_text
                extraction_method = rec_method
                # Synthesize pseudo-blocks from recovered paragraphs so caption/section loops process OCR text too!
                text_blocks = [
                    (page_rect.x0, page_rect.y0 + i * 16.0, page_rect.x1, page_rect.y0 + (i + 1) * 16.0, para, i, 0)
                    for i, para in enumerate(re.split(r"\n\s*\n", text))
                    if para.strip()
                ]
                uncertainties.append({
                    "source_id": source_id,
                    "locator": locator,
                    "issue_type": "ocr_recovered_pdf_text",
                    "detail": f"Page {page_num} text recovered via {rec_method}; verify critical digits against page image.",
                })
            elif not text.strip():
                uncertainties.append({
                    "source_id": source_id,
                    "locator": locator,
                    "issue_type": "empty_pdf_page_text",
                    "detail": f"Page {page_num} of {source_id} yielded zero extractable text.",
                })

        page_blocks_out: list[dict[str, Any]] = []
        for b_idx, b in enumerate(text_blocks, start=1):
            bx0, by0, bx1, by1, btxt = float(b[0]), float(b[1]), float(b[2]), float(b[3]), str(b[4]).strip()
            block_loc = f"{locator}:block={b_idx}"
            page_blocks_out.append({
                "block_id": f"p{page_num}_b{b_idx}",
                "locator": block_loc,
                "bbox_pt": [round(bx0, 2), round(by0, 2), round(bx1, 2), round(by1, 2)],
                "text": btxt,
            })
            flat_block = re.sub(r"\s+", " ", btxt).strip()
            cm = CAPTION_RE.match(flat_block)
            if cm:
                captions.append({
                    "label": cm.group(1).strip(),
                    "caption": cm.group(2).strip(),
                    "page": page_num,
                    "page_rotation": int(page.rotation),
                    "bbox_pt": [round(bx0, 2), round(by0, 2), round(bx1, 2), round(by1, 2)],
                    "locator": block_loc,
                })
            for ln in btxt.splitlines():
                ln_s = ln.strip()
                hm = HEADING_NUM_RE.match(ln_s)
                if hm and len(ln_s) <= 95:
                    sections.append({"heading": f"{hm.group(1)} {hm.group(2)}", "locator": block_loc, "page": page_num})

            facts.extend(extract_numeric_tokens(btxt, source_id, block_loc))

        # Structured PDF table extraction via PyMuPDF `find_tables`
        if hasattr(page, "find_tables"):
            try:
                found_tabs = page.find_tables()
                tab_list = getattr(found_tabs, "tables", []) or []
                for t_ord, tab in enumerate(tab_list, start=1):
                    extracted = tab.extract() or []
                    clean_matrix = [
                        [re.sub(r"\s+", " ", str(c or "")).strip() for c in row]
                        for row in extracted
                        if any(str(c or "").strip() for c in row)
                    ]
                    if len(clean_matrix) >= 2 and len(clean_matrix[0]) >= 2:
                        headers = [h or f"col_{ci+1}" for ci, h in enumerate(clean_matrix[0])]
                        tb_bbox = [round(float(v), 2) for v in tab.bbox]
                        t_loc_base = f"{locator}:table={t_ord}"
                        t_rows = []
                        for r_i, r_vals in enumerate(clean_matrix[1:], start=1):
                            r_label = r_vals[0] if r_vals else f"row_{r_i}"
                            r_dict = {headers[ci]: (r_vals[ci] if ci < len(r_vals) else "") for ci in range(len(headers))}
                            t_rows.append(r_dict)
                            for ci, h_name in enumerate(headers):
                                cell_v = r_vals[ci] if ci < len(r_vals) else ""
                                u_inf = _infer_unit_from_header(h_name)
                                cell_a1 = f"{col_idx_to_letters(ci)}{r_i + 1}"
                                facts.extend(
                                    extract_numeric_tokens(
                                        cell_v,
                                        source_id,
                                        f"{t_loc_base}!{cell_a1}({r_label}:{h_name})",
                                        inferred_unit=u_inf,
                                        row_label=r_label,
                                        col_header=h_name,
                                        sheet_name=f"page{page_num}_table{t_ord}",
                                        cell_a1=cell_a1,
                                    )
                                )
                        pdf_tables.append({
                            "table_id": f"p{page_num}_table{t_ord}",
                            "page": page_num,
                            "bbox_pt": tb_bbox,
                            "headers": headers,
                            "row_count": len(t_rows),
                            "rows": t_rows,
                            "locator": t_loc_base,
                        })
            except Exception:
                pass

        img_infos = page.get_images(full=True)
        page_imgs: list[dict[str, Any]] = []
        for img_ord, info in enumerate(img_infos, start=1):
            xref = info[0]
            try:
                pix_dict = doc.extract_image(xref)
            except Exception:
                pix_dict = None
            if not pix_dict or not pix_dict.get("image"):
                continue
            w = int(pix_dict.get("width", 0))
            h = int(pix_dict.get("height", 0))
            if w < 36 or h < 36:
                continue
            # `get_image_rects(xref, transform=False)` returns rects in unrotated `page.rect` display space
            rects = [[round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2)] for r in page.get_image_rects(xref)]
            img_bytes: bytes = pix_dict["image"]
            ext = pix_dict.get("ext", "png")
            digest = sha256_bytes(img_bytes)
            saved_path = None
            if extract_figures_dir:
                safe_stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", source_id)
                out_file = extract_figures_dir / f"{safe_stem}_p{page_num:02d}_img{img_ord:02d}.{ext}"
                out_file.write_bytes(img_bytes)
                saved_path = str(out_file.resolve())
            rec = {
                "page": page_num,
                "page_rotation": int(page.rotation),
                "page_size_pt": [round(float(page_rect.width), 2), round(float(page_rect.height), 2)],
                "xref": xref,
                "width_px": w,
                "height_px": h,
                "rects_pt": rects,
                "sha256": digest,
                "saved_path": saved_path,
                "locator": locator,
            }
            page_imgs.append(rec)
            extracted_images.append(rec)

        pages_out.append({
            "page": page_num,
            "page_rotation": int(page.rotation),
            "page_size_pt": [round(float(page_rect.width), 2), round(float(page_rect.height), 2)],
            "extraction_method": extraction_method,
            "locator": locator,
            "char_count": len(text),
            "text": text,
            "blocks": page_blocks_out,
            "image_count": len(page_imgs),
            "table_count": sum(1 for pt in pdf_tables if pt["page"] == page_num),
        })

    title_guess = ""
    if pages_out and pages_out[0]["text"].strip():
        first_lines = [ln.strip() for ln in pages_out[0]["text"].splitlines() if len(ln.strip()) > 6]
        if first_lines:
            title_guess = first_lines[0][:180]

    doc.close()
    return {
        "source_id": source_id,
        "path": str(pdf_path.resolve()),
        "sha256": sha256_file(pdf_path),
        "kind": "pdf",
        "page_count": len(pages_out),
        "title_guess": title_guess,
        "sections": sections,
        "captions": captions,
        "pdf_tables": pdf_tables,
        "embedded_images": extracted_images,
        "pages": pages_out,
        "verbatim_facts": facts,
        "uncertainties": uncertainties,
    }


def parse_text_source(text_path: Path, source_id: str) -> dict[str, Any]:
    """Parse Markdown, LaTeX, or plain-text documents without duplicating raw text twice."""
    raw = text_path.read_text(encoding="utf-8", errors="replace")
    ext = text_path.suffix.lower()
    sections: list[dict[str, Any]] = []
    captions: list[dict[str, Any]] = []
    facts: list[dict[str, Any]] = []

    current_sec = "Document Root"
    sec_lines: dict[str, list[tuple[int, str]]] = {current_sec: []}

    for line_no, raw_ln in enumerate(raw.splitlines(), start=1):
        ln = raw_ln.strip()
        if not ln:
            continue
        md_m = HEADING_MD_RE.match(ln)
        tex_m = HEADING_TEX_RE.search(ln)
        num_m = HEADING_NUM_RE.match(ln) if ext == ".txt" else None
        if md_m:
            current_sec = md_m.group(2).strip()
            sections.append({"heading": current_sec, "locator": f"{source_id}#L{line_no}", "line": line_no})
            sec_lines.setdefault(current_sec, [])
            continue
        if tex_m:
            current_sec = tex_m.group(1).strip()
            sections.append({"heading": current_sec, "locator": f"{source_id}#L{line_no}", "line": line_no})
            sec_lines.setdefault(current_sec, [])
            continue
        if num_m and len(ln) <= 90:
            current_sec = f"{num_m.group(1)} {num_m.group(2).strip()}"
            sections.append({"heading": current_sec, "locator": f"{source_id}#L{line_no}", "line": line_no})
            sec_lines.setdefault(current_sec, [])
            continue

        cm = CAPTION_RE.match(ln.lstrip("*_"))
        if cm:
            captions.append({
                "label": cm.group(1).strip(),
                "caption": cm.group(2).strip("*_ "),
                "line": line_no,
                "locator": f"{source_id}#L{line_no}",
            })
        sec_lines.setdefault(current_sec, []).append((line_no, ln))

    section_bodies: dict[str, str] = {}
    for sec_name, lns in sec_lines.items():
        if not lns:
            continue
        joined = "\n".join(txt for _, txt in lns)
        section_bodies[sec_name] = joined
        for ln_no, txt in lns:
            facts.extend(extract_numeric_tokens(txt, source_id, f"{source_id}::{sec_name}#L{ln_no}"))

    title_guess = sections[0]["heading"] if sections else (raw.splitlines()[0].strip("# ")[:160] if raw.strip() else source_id)
    return {
        "source_id": source_id,
        "path": str(text_path.resolve()),
        "sha256": sha256_file(text_path),
        "kind": ext.lstrip(".") or "text",
        "title_guess": title_guess,
        "sections": sections,
        "section_bodies": section_bodies,
        "captions": captions,
        "verbatim_facts": facts,
        "uncertainties": [],
    }


def _disambiguate_headers(raw_headers: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    out: list[str] = []
    for i, h in enumerate(raw_headers):
        base = h.strip() if h and h.strip() else f"col_{col_idx_to_letters(i)}"
        cnt = seen.get(base, 0) + 1
        seen[base] = cnt
        out.append(base if cnt == 1 else f"{base}__{cnt}")
    return out


def read_xlsx_workbook_structured(xlsx_path: Path) -> dict[str, Any]:
    """Parse `.xlsx` via OOXML relationships preserving sheet names, physical A1 coordinates, inlineStr, & formula checks."""
    from lxml import etree  # type: ignore

    sheets_out: list[dict[str, Any]] = []
    uncertainties: list[dict[str, Any]] = []

    with zipfile.ZipFile(xlsx_path, "r") as zf:
        names = set(zf.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            s_root = etree.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in s_root.xpath(".//*[local-name()='si']"):
                shared.append("".join(si.xpath(".//*[local-name()='t']/text()")))

        # Resolve workbook sheet names -> target worksheet XML paths via workbook.xml.rels
        rel_map: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names:
            r_root = etree.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in r_root.xpath(".//*[local-name()='Relationship']"):
                rid = rel.get("Id", "")
                tgt = rel.get("Target", "").lstrip("/")
                if not tgt.startswith("xl/"):
                    tgt = f"xl/{tgt}"
                rel_map[rid] = tgt

        sheet_entries: list[tuple[str, str]] = []
        if "xl/workbook.xml" in names:
            wb_root = etree.fromstring(zf.read("xl/workbook.xml"))
            for sh_el in wb_root.xpath(".//*[local-name()='sheet']"):
                sname = sh_el.get("name") or "Sheet"
                rid = ""
                for ak, av in sh_el.attrib.items():
                    if ak.endswith("id"):
                        rid = av
                        break
                target_xml = rel_map.get(rid, "")
                if target_xml in names:
                    sheet_entries.append((sname, target_xml))

        if not sheet_entries:
            for sf in sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")):
                sheet_entries.append((Path(sf).stem, sf))

        for sname, sf in sheet_entries:
            root = etree.fromstring(zf.read(sf))
            # Map physical_row_1based -> {col_0based: {"value": str, "a1": str, "has_uncached_formula": bool}}
            sparse_rows: dict[int, dict[int, dict[str, Any]]] = {}
            max_col = -1

            for r_ord, row_el in enumerate(root.xpath(".//*[local-name()='row']"), start=1):
                r_attr = row_el.get("r")
                phys_row = int(r_attr) if (r_attr and r_attr.isdigit()) else r_ord
                row_cells: dict[int, dict[str, Any]] = {}
                next_seq_col = 0

                for c_el in row_el.xpath("./*[local-name()='c']"):
                    c_ref = c_el.get("r", "")
                    parsed = parse_a1_coord(c_ref) if c_ref else None
                    if parsed is not None:
                        phys_row_c, col_0 = parsed
                        phys_row = phys_row_c
                    else:
                        col_0 = next_seq_col
                    next_seq_col = col_0 + 1

                    c_type = c_el.get("t", "")
                    f_nodes = c_el.xpath("./*[local-name()='f']")
                    v_nodes = c_el.xpath("./*[local-name()='v']")
                    is_nodes = c_el.xpath("./*[local-name()='is']")

                    has_formula = len(f_nodes) > 0
                    v_raw = "".join(v_nodes[0].itertext()) if v_nodes else ""
                    val_str = ""
                    uncached_formula = False

                    if c_type == "s":
                        if v_raw.strip().isdigit() and int(v_raw.strip()) < len(shared):
                            val_str = shared[int(v_raw.strip())]
                        else:
                            val_str = v_raw
                    elif c_type == "inlineStr":
                        val_str = "".join(is_nodes[0].xpath(".//*[local-name()='t']/text()")) if is_nodes else ""
                    elif c_type == "b":
                        val_str = "TRUE" if v_raw.strip() == "1" else ("FALSE" if v_raw.strip() == "0" else v_raw)
                    elif c_type == "e":
                        val_str = v_raw
                        uncached_formula = True
                    else:
                        val_str = v_raw
                        if has_formula and (not v_nodes or v_raw == ""):
                            uncached_formula = True

                    a1_addr = c_ref if c_ref else f"{col_idx_to_letters(col_0)}{phys_row}"
                    if uncached_formula:
                        f_expr = "".join(f_nodes[0].itertext()) if f_nodes else "formula"
                        uncertainties.append({
                            "issue_type": "xlsx_uncached_formula",
                            "sheet": sname,
                            "cell_a1": a1_addr,
                            "detail": f"{xlsx_path.name}#{sname}!{a1_addr} contains formula '={f_expr}' without cached evaluation value.",
                        })

                    if val_str.strip() != "" or uncached_formula:
                        row_cells[col_0] = {
                            "value": val_str.strip(),
                            "a1": a1_addr,
                            "uncached_formula": uncached_formula,
                        }
                        max_col = max(max_col, col_0)

                if row_cells:
                    sparse_rows[phys_row] = row_cells

            if not sparse_rows or max_col < 0:
                continue

            sorted_r_nums = sorted(sparse_rows.keys())
            header_row_num = sorted_r_nums[0]
            raw_hdrs = [sparse_rows[header_row_num].get(ci, {}).get("value", "") for ci in range(max_col + 1)]
            headers = _disambiguate_headers(raw_hdrs)

            dict_rows: list[dict[str, Any]] = []
            cell_map: dict[str, dict[str, Any]] = {}
            for ci, h_name in enumerate(headers):
                h_a1 = f"{col_idx_to_letters(ci)}{header_row_num}"
                cell_map[h_a1] = {"value": h_name, "row": header_row_num, "col": ci, "is_header": True}

            for r_num in sorted_r_nums[1:]:
                rc = sparse_rows[r_num]
                row_obj: dict[str, Any] = {"__physical_row__": r_num, "__cell_a1__": {}}
                for ci, h_name in enumerate(headers):
                    c_info = rc.get(ci)
                    a1_c = c_info["a1"] if c_info else f"{col_idx_to_letters(ci)}{r_num}"
                    c_val = c_info["value"] if c_info else ""
                    row_obj[h_name] = c_val
                    row_obj["__cell_a1__"][h_name] = a1_c
                    if c_info:
                        cell_map[a1_c] = {
                            "value": c_val,
                            "row": r_num,
                            "col": ci,
                            "header": h_name,
                            "uncached_formula": c_info["uncached_formula"],
                        }
                dict_rows.append(row_obj)

            sheets_out.append({
                "sheet_name": sname,
                "header_row": header_row_num,
                "headers": headers,
                "rows": dict_rows,
                "cells": cell_map,
            })

    return {"sheets": sheets_out, "uncertainties": uncertainties}


def load_tabular_dataset(
    table_path: Path,
    sheet_name: str | None = None,
    cell_range: str | None = None,
) -> tuple[list[str], list[dict[str, Any]], dict[str, Any]]:
    """Unified loader for `.csv`, `.tsv`, `.xlsx`, and `.json` supporting sheet selection and A1 range slicing."""
    ext = table_path.suffix.lower()
    meta: dict[str, Any] = {"path": str(table_path.resolve()), "sha256": sha256_file(table_path), "uncertainties": []}

    if ext in {".csv", ".tsv"}:
        delim = "\t" if ext == ".tsv" else ","
        with table_path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
            raw_matrix = list(csv.reader(fh, delimiter=delim))
        non_empty = [(idx + 1, r) for idx, r in enumerate(raw_matrix) if any(str(c).strip() for c in r)]
        if not non_empty:
            return [], [], meta
        hdr_row_num, raw_hdr = non_empty[0]
        headers = _disambiguate_headers([str(c) for c in raw_hdr])
        rows_out: list[dict[str, Any]] = []
        for phys_r, r_vals in non_empty[1:]:
            d: dict[str, Any] = {"__physical_row__": phys_r, "__cell_a1__": {}}
            for ci, h in enumerate(headers):
                a1 = f"{col_idx_to_letters(ci)}{phys_r}"
                d[h] = str(r_vals[ci]).strip() if ci < len(r_vals) else ""
                d["__cell_a1__"][h] = a1
            rows_out.append(d)
        meta["sheet_name"] = "csv"
        meta["header_row"] = hdr_row_num
        return _slice_rows_by_a1_range(headers, rows_out, hdr_row_num, cell_range, meta)

    if ext == ".xlsx":
        wb_data = read_xlsx_workbook_structured(table_path)
        sheets = wb_data["sheets"]
        if not sheets:
            meta["uncertainties"] = wb_data["uncertainties"]
            return [], [], meta
        chosen = sheets[0]
        if sheet_name:
            match = next((s for s in sheets if s["sheet_name"] == sheet_name or s["sheet_name"].lower() == sheet_name.lower()), None)
            if match is None:
                raise ValueError(f"Worksheet '{sheet_name}' not found in {table_path.name}; available: {[s['sheet_name'] for s in sheets]}")
            chosen = match
        chosen_sname = chosen["sheet_name"]
        meta["sheet_name"] = chosen_sname
        meta["header_row"] = chosen["header_row"]
        meta["uncertainties"] = [
            u for u in wb_data["uncertainties"]
            if not u.get("sheet_name") or str(u.get("sheet_name")).lower() == chosen_sname.lower()
        ]
        return _slice_rows_by_a1_range(chosen["headers"], chosen["rows"], chosen["header_row"], cell_range, meta)

    if ext == ".json":
        loaded = json.loads(table_path.read_text(encoding="utf-8"))
        if isinstance(loaded, list) and loaded and isinstance(loaded[0], dict):
            headers = _disambiguate_headers([str(k) for k in loaded[0].keys()])
            orig_keys = list(loaded[0].keys())
            rows_out = []
            for idx, item in enumerate(loaded, start=2):
                d = {"__physical_row__": idx, "__cell_a1__": {}}
                for ci, (ok, h) in enumerate(zip(orig_keys, headers)):
                    d[h] = str(item.get(ok, "")).strip()
                    d["__cell_a1__"][h] = f"{col_idx_to_letters(ci)}{idx}"
                rows_out.append(d)
            return headers, rows_out, meta

    raise ValueError(f"Unsupported tabular format or structure: {table_path}")


def _slice_rows_by_a1_range(
    headers: list[str],
    rows: list[dict[str, Any]],
    header_row: int,
    cell_range: str | None,
    meta: dict[str, Any],
) -> tuple[list[str], list[dict[str, Any]], dict[str, Any]]:
    if not cell_range:
        return headers, rows, meta
    rng = cell_range.strip()
    if "!" in rng:
        _, rng = rng.split("!", 1)
    parts = rng.split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid A1 range '{cell_range}'; expected 'A1:D10'.")
    p_start = parse_a1_coord(parts[0])
    p_end = parse_a1_coord(parts[1])
    if not p_start or not p_end:
        raise ValueError(f"Invalid A1 coordinates in range '{cell_range}'.")
    r0, c0 = min(p_start[0], p_end[0]), min(p_start[1], p_end[1])
    r1, c1 = max(p_start[0], p_end[0]), max(p_start[1], p_end[1])

    sel_headers = [headers[ci] for ci in range(max(0, c0), min(len(headers), c1 + 1))]
    # If r0 > header_row and r0 matches one of the data rows as a custom sub-table header, keep data rows within [r0..r1]
    sel_rows = []
    for r in rows:
        pr = int(r.get("__physical_row__", 0))
        if r0 <= pr <= r1:
            sub = {"__physical_row__": pr, "__cell_a1__": {h: r["__cell_a1__"][h] for h in sel_headers if h in r.get("__cell_a1__", {})}}
            for h in sel_headers:
                sub[h] = r.get(h, "")
            sel_rows.append(sub)
    meta["sliced_range"] = f"{col_idx_to_letters(c0)}{r0}:{col_idx_to_letters(c1)}{r1}"
    if meta.get("uncertainties"):
        filtered_u = []
        for u in meta["uncertainties"]:
            ua1 = parse_a1_coord(str(u.get("cell_a1", "")))
            if ua1 is None or (r0 <= ua1[0] <= r1 and c0 <= ua1[1] <= c1):
                filtered_u.append(u)
        meta["uncertainties"] = filtered_u
    return sel_headers, sel_rows, meta


def parse_table_source(table_path: Path, source_id: str) -> dict[str, Any]:
    """Ingest full CSV/TSV/XLSX/JSON tables with exact sheet + A1 cell locators."""
    ext = table_path.suffix.lower()
    facts: list[dict[str, Any]] = []
    uncertainties: list[dict[str, Any]] = []
    sheets_summary: list[dict[str, Any]] = []
    all_columns: list[str] = []
    total_rows = 0

    if ext == ".xlsx":
        wb_data = read_xlsx_workbook_structured(table_path)
        uncertainties.extend(wb_data["uncertainties"])
        for sh in wb_data["sheets"]:
            sname = sh["sheet_name"]
            hdrs = sh["headers"]
            if not all_columns:
                all_columns = hdrs
            s_rows = sh["rows"]
            total_rows += len(s_rows)
            clean_preview_rows = []
            for r in s_rows:
                phys_r = r["__physical_row__"]
                row_label = str(r.get(hdrs[0], f"row_{phys_r}")) if hdrs else f"row_{phys_r}"
                clean_r = {h: r.get(h, "") for h in hdrs}
                clean_r["_row"] = phys_r
                clean_preview_rows.append(clean_r)
                for h in hdrs:
                    a1 = r["__cell_a1__"][h]
                    cell_v = str(r.get(h, ""))
                    u_inf = _infer_unit_from_header(h)
                    loc = f"{source_id}#{sname}!{a1}({row_label}:{h})"
                    facts.extend(
                        extract_numeric_tokens(
                            cell_v,
                            source_id,
                            loc,
                            inferred_unit=u_inf,
                            row_label=row_label,
                            col_header=h,
                            sheet_name=sname,
                            cell_a1=a1,
                        )
                    )
            sheets_summary.append({
                "sheet_name": sname,
                "header_row": sh["header_row"],
                "columns": hdrs,
                "row_count": len(s_rows),
                "rows": clean_preview_rows,
            })
    elif ext == ".json":
        raw_txt = table_path.read_text(encoding="utf-8")
        loaded = json.loads(raw_txt)
        if isinstance(loaded, list) and loaded and isinstance(loaded[0], dict):
            hdrs, s_rows, _ = load_tabular_dataset(table_path)
            all_columns = hdrs
            total_rows = len(s_rows)
            clean_rows = []
            for r in s_rows:
                phys_r = r["__physical_row__"]
                row_label = str(r.get(hdrs[0], f"row_{phys_r}")) if hdrs else f"row_{phys_r}"
                clean_rows.append({h: r.get(h, "") for h in hdrs})
                for h in hdrs:
                    a1 = r["__cell_a1__"][h]
                    u_inf = _infer_unit_from_header(h)
                    facts.extend(
                        extract_numeric_tokens(
                            str(r.get(h, "")),
                            source_id,
                            f"{source_id}!{a1}({row_label}:{h})",
                            inferred_unit=u_inf,
                            row_label=row_label,
                            col_header=h,
                            sheet_name="json",
                            cell_a1=a1,
                        )
                    )
            sheets_summary.append({"sheet_name": "json", "columns": hdrs, "row_count": total_rows, "rows": clean_rows})
        else:
            facts.extend(extract_numeric_tokens(json.dumps(loaded, ensure_ascii=False), source_id, f"{source_id}#json"))
    else:
        hdrs, s_rows, meta = load_tabular_dataset(table_path)
        all_columns = hdrs
        total_rows = len(s_rows)
        clean_rows = []
        for r in s_rows:
            phys_r = r["__physical_row__"]
            row_label = str(r.get(hdrs[0], f"row_{phys_r}")) if hdrs else f"row_{phys_r}"
            cr = {h: r.get(h, "") for h in hdrs}
            cr["_row"] = phys_r
            clean_rows.append(cr)
            for h in hdrs:
                a1 = r["__cell_a1__"][h]
                u_inf = _infer_unit_from_header(h)
                facts.extend(
                    extract_numeric_tokens(
                        str(r.get(h, "")),
                        source_id,
                        f"{source_id}!{a1}({row_label}:{h})",
                        inferred_unit=u_inf,
                        row_label=row_label,
                        col_header=h,
                        sheet_name="csv",
                        cell_a1=a1,
                    )
                )
        sheets_summary.append({
            "sheet_name": "csv",
            "header_row": meta.get("header_row", 1),
            "columns": hdrs,
            "row_count": total_rows,
            "rows": clean_rows,
        })

    return {
        "source_id": source_id,
        "path": str(table_path.resolve()),
        "sha256": sha256_file(table_path),
        "kind": "data_table",
        "columns": all_columns,
        "row_count": total_rows,
        "sheets": sheets_summary,
        "rows": sheets_summary[0]["rows"] if len(sheets_summary) == 1 else [],
        "verbatim_facts": facts,
        "uncertainties": uncertainties,
    }


def estimate_slot_budget(width_pt: float, height_pt: float, default_font_pt: float = 16.0, is_cjk: bool = True) -> dict[str, int]:
    usable_w = max(12.0, width_pt - 16.0)
    usable_h = max(12.0, height_pt - 12.0)
    char_em = default_font_pt * (1.02 if is_cjk else 0.56)
    line_h = default_font_pt * 1.36
    max_chars_per_line = max(1, int(math.floor(usable_w / max(char_em, 1.0))))
    max_lines = max(1, int(math.floor(usable_h / max(line_h, 1.0))))
    return {
        "max_chars_per_line": max_chars_per_line,
        "max_lines": max_lines,
        "recommended_max_total_chars": max_chars_per_line * max_lines,
    }


def _extract_theme_summary(master: Any) -> dict[str, Any]:
    theme_info: dict[str, Any] = {
        "theme_sha256": None,
        "major_latin_font": None,
        "minor_latin_font": None,
        "major_ea_font": None,
        "minor_ea_font": None,
        "scheme_colors": {},
    }
    for rel in master.part.rels.values():
        if "theme" in rel.reltype:
            theme_part = rel.target_part
            blob = theme_part.blob
            theme_info["theme_sha256"] = sha256_bytes(blob)
            try:
                from lxml import etree  # type: ignore

                root = etree.fromstring(blob)
                ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
                maj_lat = root.xpath(".//a:fontScheme/a:majorFont/a:latin/@typeface", namespaces=ns)
                min_lat = root.xpath(".//a:fontScheme/a:minorFont/a:latin/@typeface", namespaces=ns)
                maj_ea = root.xpath(".//a:fontScheme/a:majorFont/a:ea/@typeface", namespaces=ns)
                min_ea = root.xpath(".//a:fontScheme/a:minorFont/a:ea/@typeface", namespaces=ns)
                theme_info["major_latin_font"] = maj_lat[0] if maj_lat else None
                theme_info["minor_latin_font"] = min_lat[0] if min_lat else None
                theme_info["major_ea_font"] = maj_ea[0] if maj_ea else None
                theme_info["minor_ea_font"] = min_ea[0] if min_ea else None
                for clr_node in root.xpath(".//a:clrScheme/*", namespaces=ns):
                    cname = etree.QName(clr_node).localname
                    srgb = clr_node.xpath(".//a:srgbClr/@val", namespaces=ns)
                    sys_clr = root_sys if (root_sys := clr_node.xpath(".//a:sysClr/@lastClr", namespaces=ns)) else []
                    if srgb:
                        theme_info["scheme_colors"][cname] = f"#{srgb[0]}"
                    elif sys_clr:
                        theme_info["scheme_colors"][cname] = f"#{sys_clr[0]}"
            except Exception:
                pass
            break
    return theme_info


def extract_notes_info(slide: Any) -> dict[str, Any]:
    """Extract speaker notes text AND non-placeholder graphics/images count on `notes_slide`."""
    if not slide.has_notes_slide:
        return {"text": "", "extra_graphics_count": 0, "notes_xml_sha256": None}
    ns = slide.notes_slide
    chunks: list[str] = []
    primary_id = -1
    extra_graphics = 0
    if ns.notes_text_frame is not None:
        txt = ns.notes_text_frame.text.strip()
        if txt:
            chunks.append(txt)
        for ph in ns.placeholders:
            if "BODY" in str(ph.placeholder_format.type):
                primary_id = ph.shape_id
                break
    for shp in ns.shapes:
        if shp.shape_id == primary_id:
            continue
        if shp.is_placeholder and any(k in str(shp.placeholder_format.type) for k in ("SLIDE_IMAGE", "SLIDE_NUMBER", "HEADER", "FOOTER", "DATE")):
            continue
        if shp.has_text_frame:
            t = shp.text_frame.text.strip()
            if t and t not in chunks:
                chunks.append(t)
        else:
            extra_graphics += 1
    return {
        "text": "\n".join(chunks).strip(),
        "extra_graphics_count": extra_graphics,
        "notes_xml_sha256": sha256_bytes(ns._element.xml.encode("utf-8")),
    }


def extract_notes_text(slide: Any) -> str:
    return str(extract_notes_info(slide)["text"])


def _iter_shapes_with_transforms(
    shapes: Any,
    group_prefix: str = "",
    parent_transform: tuple[float, float, float, float, float, float, float, float] | None = None,
) -> list[tuple[Any, str, tuple[float, float, float, float]]]:
    """Yield `(shape, group_path, canvas_bbox_pt)` resolving nested `<a:xfrm>` group child-to-canvas transforms."""
    from pptx.enum.shapes import MSO_SHAPE_TYPE  # type: ignore

    ns_a = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    items: list[tuple[Any, str, tuple[float, float, float, float]]] = []

    for shp in shapes:
        gpath = f"{group_prefix}/{shp.name}" if group_prefix else shp.name
        raw_l = emu_to_pt(shp.left)
        raw_t = emu_to_pt(shp.top)
        raw_w = emu_to_pt(shp.width)
        raw_h = emu_to_pt(shp.height)

        if parent_transform is not None:
            gx, gy, gw, gh, chx, chy, chw, chh = parent_transform
            sx = gw / chh_or_w if (chh_or_w := max(0.01, chw)) else 1.0
            sy = gh / max(0.01, chh)
            eff_l = round(gx + (raw_l - chx) * sx, 2)
            eff_t = round(gy + (raw_t - chy) * sy, 2)
            eff_w = round(raw_w * sx, 2)
            eff_h = round(raw_h * sy, 2)
        else:
            eff_l, eff_t, eff_w, eff_h = raw_l, raw_t, raw_w, raw_h

        canvas_box = (eff_l, eff_t, eff_w, eff_h)
        if shp.shape_type == MSO_SHAPE_TYPE.GROUP and hasattr(shp, "shapes"):
            items.append((shp, gpath, canvas_box))
            grp_sp_pr = shp._element.find(f"{ns_a}grpSpPr")
            xfrm = grp_sp_pr.find(f"{ns_a}xfrm") if grp_sp_pr is not None else shp._element.find(f".//{ns_a}xfrm")
            ch_off = xfrm.find(f"{ns_a}chOff") if xfrm is not None else None
            ch_ext = xfrm.find(f"{ns_a}chExt") if xfrm is not None else None
            if ch_off is not None and ch_ext is not None:
                chx = emu_to_pt(int(ch_off.get("x", "0")))
                chy = emu_to_pt(int(ch_off.get("y", "0")))
                chw = max(0.01, emu_to_pt(int(ch_ext.get("cx", str(int(eff_w * EMU_PER_PT) or 1)))))
                chh = max(0.01, emu_to_pt(int(ch_ext.get("cy", str(int(eff_h * EMU_PER_PT) or 1)))))
                child_tf = (eff_l, eff_t, eff_w, eff_h, chx, chy, chw, chh)
            else:
                child_tf = (eff_l, eff_t, eff_w, eff_h, eff_l, eff_t, max(0.01, eff_w), max(0.01, eff_h))
            items.extend(_iter_shapes_with_transforms(shp.shapes, gpath, child_tf))
        else:
            items.append((shp, gpath, canvas_box))
    return items


def inspect_pptx(pptx_path: Path) -> dict[str, Any]:
    """Deep-inspect a PowerPoint `.pptx` template or starting deck (groups, SmartArt, charts+workbooks, links)."""
    from pptx import Presentation  # type: ignore
    from pptx.enum.shapes import MSO_SHAPE_TYPE  # type: ignore

    prs = Presentation(str(pptx_path))
    w_pt = emu_to_pt(prs.slide_width)
    h_pt = emu_to_pt(prs.slide_height)
    ratio = round(w_pt / max(h_pt, 1.0), 3)
    aspect_label = "16:9" if abs(ratio - 16 / 9) < 0.08 else ("4:3" if abs(ratio - 4 / 3) < 0.08 else f"{ratio}:1")

    masters_out: list[dict[str, Any]] = []
    layouts_flat: list[dict[str, Any]] = []

    for m_idx, master in enumerate(prs.slide_masters):
        master_xml_hash = sha256_bytes(master._element.xml.encode("utf-8"))
        master_dep_hashes = sorted(
            f"{rel.reltype.split('/')[-1]}:{sha256_bytes(rel.target_part.blob)}"
            for rel in master.part.rels.values()
            if not rel.is_external and "slideLayout" not in rel.reltype
        )
        theme_summary = _extract_theme_summary(master)
        l_refs: list[dict[str, Any]] = []
        for l_idx, layout in enumerate(master.slide_layouts):
            phs: list[dict[str, Any]] = []
            for ph in layout.placeholders:
                pw = emu_to_pt(ph.width)
                ph_h = emu_to_pt(ph.height)
                ph_type_str = str(ph.placeholder_format.type)
                default_f = 24.0 if "TITLE" in ph_type_str else 16.0
                phs.append({
                    "idx": int(ph.placeholder_format.idx),
                    "type": ph_type_str,
                    "name": ph.name,
                    "left_pt": emu_to_pt(ph.left),
                    "top_pt": emu_to_pt(ph.top),
                    "width_pt": pw,
                    "height_pt": ph_h,
                    "budget_cjk": estimate_slot_budget(pw, ph_h, default_f, is_cjk=True),
                    "budget_en": estimate_slot_budget(pw, ph_h, default_f, is_cjk=False),
                })
            l_rec = {
                "master_index": m_idx,
                "layout_index": l_idx,
                "name": layout.name,
                "layout_xml_sha256": sha256_bytes(layout._element.xml.encode("utf-8")),
                "placeholder_count": len(phs),
                "placeholders": phs,
            }
            layouts_flat.append(l_rec)
            l_refs.append({"layout_index": l_idx, "name": layout.name, "layout_xml_sha256": l_rec["layout_xml_sha256"]})

        masters_out.append({
            "master_index": m_idx,
            "master_xml_sha256": master_xml_hash,
            "master_dependencies_sha256": sha256_bytes("|".join(master_dep_hashes).encode("utf-8")),
            "theme": theme_summary,
            "layout_count": len(l_refs),
            "layout_refs": l_refs,
        })

    partname_to_sid = {str(s.part.partname): int(s.slide_id) for s in prs.slides}
    slides_out: list[dict[str, Any]] = []

    for s_idx, slide in enumerate(prs.slides, start=1):
        is_hidden = slide._element.get("show") in {"0", "false"}
        title_text = slide.shapes.title.text.strip() if slide.shapes.title is not None else ""
        bullets: list[str] = []
        tables_data: list[dict[str, Any]] = []
        charts_data: list[dict[str, Any]] = []
        smartart_parts: list[str] = []
        internal_slide_links: list[int] = []
        images_data: list[dict[str, Any]] = []
        shapes_summary: list[dict[str, Any]] = []
        has_footer = False
        has_slide_number = False

        for rel in slide.part.rels.values():
            if not rel.is_external:
                t_pn = str(rel.target_part.partname)
                if "diagramData" in rel.reltype or "/diagrams/" in t_pn:
                    smartart_parts.append(f"{Path(t_pn).name}:{sha256_bytes(rel.target_part.blob)[:16]}")
                elif t_pn in partname_to_sid and "slide" in rel.reltype and "slideLayout" not in rel.reltype and "notesSlide" not in rel.reltype:
                    internal_slide_links.append(partname_to_sid[t_pn])

        for shp, gpath, cbox in _iter_shapes_with_transforms(slide.shapes):
            is_group = shp.shape_type == MSO_SHAPE_TYPE.GROUP
            is_ph = shp.is_placeholder
            ph_idx = int(shp.placeholder_format.idx) if is_ph else None
            ph_type = str(shp.placeholder_format.type) if is_ph else None
            rot = round(float(getattr(shp, "rotation", 0.0) or 0.0), 2)
            if ph_type and "FOOTER" in ph_type:
                has_footer = True
            if ph_type and "SLIDE_NUMBER" in ph_type:
                has_slide_number = True

            s_rec: dict[str, Any] = {
                "shape_id": shp.shape_id,
                "name": shp.name,
                "group_path": gpath,
                "shape_type": str(shp.shape_type),
                "is_placeholder": is_ph,
                "placeholder_idx": ph_idx,
                "placeholder_type": ph_type,
                "rotation_deg": rot,
                "left_pt": cbox[0],
                "top_pt": cbox[1],
                "width_pt": cbox[2],
                "height_pt": cbox[3],
                "xml_sha256": sha256_bytes(shp._element.xml.encode("utf-8")),
            }
            if is_group:
                shapes_summary.append(s_rec)
                continue

            if shp.has_text_frame:
                paras = [p.text.strip() for p in shp.text_frame.paragraphs if p.text.strip()]
                s_rec["paragraphs"] = paras
                if slide.shapes.title is not None and shp.shape_id == slide.shapes.title.shape_id:
                    pass
                elif (ph_type and any(k in ph_type for k in ("FOOTER", "SLIDE_NUMBER", "DATE"))) or (
                    "/" not in gpath and cbox[1] >= h_pt * 0.90
                ):
                    if paras:
                        has_footer = True
                        if any(re.search(r"(?:^\s*|\|\s*)\d+\s*/\s*\d+\s*$", p_str) or p_str.isdigit() for p_str in paras):
                            has_slide_number = True
                else:
                    bullets.extend(paras)
                    if not title_text and paras and cbox[1] < h_pt * 0.22:
                        title_text = paras[0]

            if shp.has_table:
                tbl_rows: list[list[str]] = []
                merge_spans: list[dict[str, int]] = []
                for r_i, r in enumerate(shp.table.rows):
                    row_cells = []
                    for c_i, c in enumerate(r.cells):
                        is_spanned = bool(getattr(c, "is_spanned", False))
                        row_cells.append("" if is_spanned else c.text.strip())
                        if getattr(c, "is_merge_origin", False):
                            merge_spans.append({
                                "row": r_i,
                                "col": c_i,
                                "span_height": int(getattr(c, "span_height", 1) or 1),
                                "span_width": int(getattr(c, "span_width", 1) or 1),
                            })
                    tbl_rows.append(row_cells)
                tables_data.append({"shape_id": shp.shape_id, "rows": tbl_rows, "merge_spans": merge_spans})
                s_rec["table_rows"] = len(tbl_rows)

            if getattr(shp, "has_chart", False):
                try:
                    ch = shp.chart
                    wb_hash = None
                    if getattr(ch.part, "chart_workbook", None) and getattr(ch.part.chart_workbook, "xlsx_part", None):
                        wb_hash = sha256_bytes(ch.part.chart_workbook.xlsx_part.blob)
                    cats = []
                    try:
                        if ch.plots and ch.plots[0].categories:
                            cats = [str(c) for c in ch.plots[0].categories]
                    except Exception:
                        pass
                    series_list = []
                    for ser in ch.series:
                        series_list.append({
                            "name": str(getattr(ser, "name", "")),
                            "values": [v for v in getattr(ser, "values", []) if v is not None],
                        })
                    ch_rec = {
                        "shape_id": shp.shape_id,
                        "chart_type": str(ch.chart_type),
                        "categories": cats,
                        "series": series_list,
                        "workbook_sha256": wb_hash,
                        "chart_xml_sha256": sha256_bytes(ch.part.blob),
                    }
                    charts_data.append(ch_rec)
                    s_rec["has_chart"] = True
                except Exception:
                    s_rec["has_chart"] = True

            if shp.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(shp, "image"):
                try:
                    img_blob = shp.image.blob
                    img_rec = {
                        "shape_id": shp.shape_id,
                        "name": shp.name,
                        "group_path": gpath,
                        "ext": shp.image.ext,
                        "sha256": sha256_bytes(img_blob),
                        "native_px": list(shp.image.size),
                        "rotation_deg": rot,
                        "crop": [
                            round(float(getattr(shp, "crop_left", 0.0) or 0.0), 4),
                            round(float(getattr(shp, "crop_top", 0.0) or 0.0), 4),
                            round(float(getattr(shp, "crop_right", 0.0) or 0.0), 4),
                            round(float(getattr(shp, "crop_bottom", 0.0) or 0.0), 4),
                        ],
                        "left_pt": cbox[0],
                        "top_pt": cbox[1],
                        "width_pt": cbox[2],
                        "height_pt": cbox[3],
                    }
                    images_data.append(img_rec)
                    s_rec["image_sha256"] = img_rec["sha256"]
                except Exception:
                    pass

            shapes_summary.append(s_rec)

        notes_info = extract_notes_info(slide)
        rel_targets = sorted(
            f"{rel.reltype.split('/')[-1]}:{rel.target_ref if rel.is_external else sha256_bytes(rel.target_part.blob)[:16]}"
            for rel in slide.part.rels.values()
            if "slideLayout" not in rel.reltype
        )

        slides_out.append({
            "slide_number": s_idx,
            "slide_id": int(slide.slide_id),
            "is_hidden": is_hidden,
            "slide_xml_sha256": sha256_bytes(slide._element.xml.encode("utf-8")),
            "rel_content_signature": rel_targets,
            "layout_name": slide.slide_layout.name if slide.slide_layout else "",
            "layout_xml_sha256": sha256_bytes(slide.slide_layout._element.xml.encode("utf-8")) if slide.slide_layout else "",
            "title": title_text,
            "bullets": bullets,
            "tables": [t["rows"] for t in tables_data],
            "table_structures": tables_data,
            "charts": charts_data,
            "smartart_parts": sorted(smartart_parts),
            "internal_slide_links": sorted(internal_slide_links),
            "images": images_data,
            "has_footer": has_footer,
            "has_slide_number": has_slide_number,
            "speaker_notes": notes_info["text"],
            "notes_extra_graphics_count": notes_info["extra_graphics_count"],
            "notes_xml_sha256": notes_info["notes_xml_sha256"],
            "shapes": shapes_summary,
        })

    return {
        "path": str(pptx_path.resolve()),
        "sha256": sha256_file(pptx_path),
        "file_name": pptx_path.name,
        "slide_width_pt": w_pt,
        "slide_height_pt": h_pt,
        "aspect_ratio": aspect_label,
        "master_count": len(masters_out),
        "masters": masters_out,
        "layouts": layouts_flat,
        "slide_count": len(slides_out),
        "hidden_slide_count": sum(1 for s in slides_out if s["is_hidden"]),
        "slides": slides_out,
    }


def _disambiguate_source_ids(paths: list[Path]) -> dict[Path, str]:
    counts: dict[str, int] = {}
    for p in paths:
        counts[p.name] = counts.get(p.name, 0) + 1
    out: dict[Path, str] = {}
    for p in paths:
        if counts[p.name] == 1:
            out[p] = p.name
        else:
            out[p] = f"{p.parent.name}/{p.name}" if p.parent.name else str(p)
    return out


def build_compact_inventory(bundle: dict[str, Any]) -> dict[str, Any]:
    """Produce a token-lean inventory for Agent inspection without duplicating full page text or fact arrays."""
    return {
        "source_inventory": bundle.get("source_inventory", []),
        "documents": [
            {
                "source_id": d["source_id"],
                "kind": d["kind"],
                "page_count": d.get("page_count"),
                "title_guess": d.get("title_guess"),
                "sections": d.get("sections", []),
                "captions": d.get("captions", []),
                "pdf_tables": [
                    {"table_id": t["table_id"], "page": t["page"], "headers": t["headers"], "row_count": t["row_count"], "locator": t["locator"]}
                    for t in d.get("pdf_tables", [])
                ],
                "embedded_images": [
                    {"page": im["page"], "width_px": im["width_px"], "height_px": im["height_px"], "rects_pt": im["rects_pt"], "saved_path": im["saved_path"]}
                    for im in d.get("embedded_images", [])
                ],
            }
            for d in bundle.get("documents", [])
        ],
        "tables": [
            {
                "source_id": t["source_id"],
                "sheets": [
                    {"sheet_name": s["sheet_name"], "columns": s["columns"], "row_count": s["row_count"], "sample_rows": s["rows"][:8]}
                    for s in t.get("sheets", [])
                ],
            }
            for t in bundle.get("tables", [])
        ],
        "standalone_images": bundle.get("standalone_images", []),
        "pptx_files": [
            {
                "file_name": p["file_name"],
                "path": p["path"],
                "aspect_ratio": p["aspect_ratio"],
                "master_count": p["master_count"],
                "layouts": [
                    {
                        "master_index": l["master_index"],
                        "layout_index": l["layout_index"],
                        "name": l["name"],
                        "placeholders": [
                            {"idx": ph["idx"], "type": ph["type"], "left_pt": ph["left_pt"], "width_pt": ph["width_pt"], "height_pt": ph["height_pt"]}
                            for ph in l["placeholders"]
                        ],
                    }
                    for l in p.get("layouts", [])
                ],
                "slide_count": p["slide_count"],
                "slides": [
                    {
                        "slide_number": s["slide_number"],
                        "slide_id": s["slide_id"],
                        "layout_name": s["layout_name"],
                        "title": s["title"],
                        "bullet_count": len(s["bullets"]),
                        "table_shapes": [t["shape_id"] for t in s.get("table_structures", [])],
                        "chart_shapes": [c["shape_id"] for c in s.get("charts", [])],
                        "image_shapes": [im["shape_id"] for im in s.get("images", [])],
                        "smartart_count": len(s.get("smartart_parts", [])),
                    }
                    for s in p.get("slides", [])
                ],
            }
            for p in bundle.get("pptx_files", [])
        ],
        "verbatim_fact_count": bundle.get("verbatim_fact_count", 0),
        "uncertainties": bundle.get("uncertainties", []),
    }


def ingest_bundle(
    inputs: list[Path],
    output_json: Path,
    extract_figures_dir: Path | None = None,
    compact_inventory_out: Path | None = None,
) -> dict[str, Any]:
    """Ingest papers, full A1-indexed tables, standalone images, and PPTX decks into `source_bundle.json`."""
    from PIL import Image  # type: ignore

    documents: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    standalone_images: list[dict[str, Any]] = []
    pptx_inspections: list[dict[str, Any]] = []
    all_facts: list[dict[str, Any]] = []
    source_inventory: list[dict[str, Any]] = []
    bundle_uncertainties: list[dict[str, Any]] = []
    hard_failures = 0

    existing_paths = [p for p in inputs if p.is_file()]
    sid_map = _disambiguate_source_ids(existing_paths)

    for p in inputs:
        if not p.is_file():
            hard_failures += 1
            source_inventory.append({"path": str(p), "status": "missing_input_file"})
            bundle_uncertainties.append({"issue_type": "missing_source_file", "detail": f"Requested input file missing: {p}"})
            continue

        sid = sid_map[p]
        ext = p.suffix.lower()
        try:
            if ext == ".pdf":
                doc_rec = parse_pdf_source(p, sid, extract_figures_dir=extract_figures_dir)
                documents.append(doc_rec)
                all_facts.extend(doc_rec["verbatim_facts"])
                bundle_uncertainties.extend(doc_rec.get("uncertainties", []))
                source_inventory.append({"source_id": sid, "path": doc_rec["path"], "sha256": doc_rec["sha256"], "kind": "pdf", "status": "ingested"})
            elif ext in {".md", ".tex", ".txt"}:
                doc_rec = parse_text_source(p, sid)
                documents.append(doc_rec)
                all_facts.extend(doc_rec["verbatim_facts"])
                source_inventory.append({"source_id": sid, "path": doc_rec["path"], "sha256": doc_rec["sha256"], "kind": "text", "status": "ingested"})
            elif ext in {".csv", ".tsv", ".xlsx", ".json"}:
                tbl_rec = parse_table_source(p, sid)
                tables.append(tbl_rec)
                all_facts.extend(tbl_rec["verbatim_facts"])
                bundle_uncertainties.extend(tbl_rec.get("uncertainties", []))
                source_inventory.append({"source_id": sid, "path": tbl_rec["path"], "sha256": tbl_rec["sha256"], "kind": "data_table", "status": "ingested"})
            elif ext in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}:
                with Image.open(p) as im:
                    iw, ih = im.size
                img_entry = {"source_id": sid, "path": str(p.resolve()), "sha256": sha256_file(p), "width_px": iw, "height_px": ih}
                standalone_images.append(img_entry)
                source_inventory.append({**img_entry, "kind": "image", "status": "ingested"})
            elif ext == ".pptx":
                p_info = inspect_pptx(p)
                pptx_inspections.append(p_info)
                for s_rec in p_info.get("slides", []):
                    s_loc = f"{sid}#slide_id={s_rec['slide_id']}:slide={s_rec['slide_number']}"
                    s_chunks = [str(s_rec.get("title", ""))] + [str(b) for b in s_rec.get("bullets", [])] + [str(s_rec.get("speaker_notes", ""))]
                    for sh_item in s_rec.get("shapes", []):
                        if sh_item.get("text"):
                            s_chunks.append(str(sh_item["text"]))
                    all_facts.extend(extract_numeric_tokens("\n".join(c for c in s_chunks if c), sid, s_loc))
                    for tbl_rows in s_rec.get("tables", []):
                        if not tbl_rows:
                            continue
                        hdr_row = [str(c) for c in tbl_rows[0]]
                        for r_cells in tbl_rows[1:]:
                            r_lbl = str(r_cells[0]) if r_cells else ""
                            for c_idx, cell_val in enumerate(r_cells):
                                col_h = hdr_row[c_idx] if c_idx < len(hdr_row) else f"col_{c_idx + 1}"
                                all_facts.extend(
                                    extract_numeric_tokens(
                                        str(cell_val),
                                        sid,
                                        s_loc,
                                        inferred_unit=_infer_unit_from_header(col_h),
                                        row_label=r_lbl,
                                        col_header=col_h,
                                    )
                                )
                    for ch_rec in s_rec.get("charts", []):
                        for ser in ch_rec.get("series", []):
                            ser_name = str(ser.get("name", ""))
                            for v_val in ser.get("values", []):
                                if v_val is not None:
                                    all_facts.extend(
                                        extract_numeric_tokens(
                                            str(v_val),
                                            sid,
                                            s_loc,
                                            inferred_unit=_infer_unit_from_header(ser_name),
                                            col_header=ser_name,
                                        )
                                    )
                source_inventory.append({"source_id": sid, "path": p_info["path"], "sha256": p_info["sha256"], "kind": "pptx", "status": "inspected"})
            else:
                source_inventory.append({"source_id": sid, "path": str(p.resolve()), "sha256": sha256_file(p), "kind": ext, "status": "unsupported_format"})
                bundle_uncertainties.append({"issue_type": "unsupported_source_format", "detail": f"Unsupported source format '{ext}': {p.name}"})
        except Exception as exc:
            hard_failures += 1
            source_inventory.append({"source_id": sid, "path": str(p.resolve()), "kind": ext, "status": "extraction_failed", "error": str(exc)})
            bundle_uncertainties.append({"issue_type": "source_extraction_failed", "detail": f"Failed parsing {p.name}: {exc}"})

    bundle = {
        "status": "partial" if hard_failures > 0 else "ok",
        "failed_input_count": hard_failures,
        "source_inventory": source_inventory,
        "document_count": len(documents),
        "table_count": len(tables),
        "image_count": len(standalone_images),
        "pptx_count": len(pptx_inspections),
        "verbatim_fact_count": len(all_facts),
        "documents": documents,
        "tables": tables,
        "standalone_images": standalone_images,
        "pptx_files": pptx_inspections,
        "verbatim_facts": all_facts,
        "uncertainties": bundle_uncertainties,
    }
    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(json.dumps(bundle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if compact_inventory_out is not None:
        compact = build_compact_inventory(bundle)
        compact_inventory_out.parent.mkdir(parents=True, exist_ok=True)
        compact_inventory_out.write_text(json.dumps(compact, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return bundle


def main() -> int:
    ap = argparse.ArgumentParser(description="Ingest scientific papers, A1-indexed tables, images, and PPTX decks")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ing = sub.add_parser("ingest")
    p_ing.add_argument("--inputs", type=Path, nargs="+", required=True)
    p_ing.add_argument("--output", type=Path, required=True)
    p_ing.add_argument("--compact-out", type=Path, default=None)
    p_ing.add_argument("--extract-figures-dir", type=Path, default=None)

    p_pptx = sub.add_parser("inspect-pptx")
    p_pptx.add_argument("--pptx", type=Path, required=True)
    p_pptx.add_argument("--output", type=Path, default=None)

    args = ap.parse_args()
    if args.cmd == "ingest":
        bundle = ingest_bundle(args.inputs, args.output, args.extract_figures_dir, args.compact_out)
        print(
            json.dumps(
                {
                    "status": bundle["status"],
                    "failed_inputs": bundle["failed_input_count"],
                    "documents": bundle["document_count"],
                    "tables": bundle["table_count"],
                    "images": bundle["image_count"],
                    "pptx_files": bundle["pptx_count"],
                    "verbatim_fact_count": bundle["verbatim_fact_count"],
                    "uncertainties": len(bundle["uncertainties"]),
                    "output": str(args.output),
                },
                ensure_ascii=False,
            )
        )
        return 0 if bundle["failed_input_count"] == 0 else 1
    if args.cmd == "inspect-pptx":
        info = inspect_pptx(args.pptx)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(
            json.dumps(
                {
                    "path": info["path"],
                    "aspect_ratio": info["aspect_ratio"],
                    "master_count": info["master_count"],
                    "layouts": [l["name"] for l in info["layouts"]],
                    "slide_count": info["slide_count"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
