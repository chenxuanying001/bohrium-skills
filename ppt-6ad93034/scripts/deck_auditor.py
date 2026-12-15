#!/usr/bin/env python3
"""Claim- & Cell-Bound Presentation Science, Template Fit & Render Verification Auditor (v4.0).

Key v4.0 upgrades (closing Codex v3 P0.3 & P1.1 findings):
1. Claim-Ledger & Exact-Locator Scientific Verification:
   - Consumes `claim_ledger.json` (plus slide/evidence claim records) as a first-class runtime authority.
   - Resolves every `source_file` against `source_inventory` (rejecting unknown source files as hard errors)
     and resolves every `locator` against actual PDF pages/blocks/tables, worksheet names + A1 cells, and text lines.
   - Enforces variable identity (`n = 128` never passes against `k = 128` or ratio `12/128`), comparator direction
     (`p > 0.01` never passes against `p < 0.01`), strict units (`%` != `pp` on raw values; no wildcard unit swapping),
     prose sign direction, and sheet- + metric-column-exact uncertainty pairing (`±`).
   - Computes named two-operand deltas on demand with `Decimal` arithmetic (verifying operand order and unit).
   - Scopes rounding detection to the linked locator/metric so valid integers NEVER false-fail due to unrelated decimals.
   - Treats unbound inherited chart caches and grouped diagram numbers as review warnings rather than false blockers.
2. Evidence Coverage & Headline Integrity:
   - Requires matching `pptx_sha256`, unique valid `1..N` slide numbers, matching `slide_id`s, and independent
     headline/claim coverage (rejecting figure-only links on slides making independent headline assertions).
3. Positive Template Fit & Physical Render Verification:
   - Checks full template fingerprint (`master_xml_sha256` + `theme_sha256` + `layout_xml_sha256`), measured text
     and merged-table cell fit (`measure_native_table_fit`), layered-panel-aware overlap, physical Pillow decode
     of every unique `slide_01..NN.png` + `contact_sheet.png`, stale extra PNG detection, safe PDF opening,
     hidden-slide reconciliation, PDF title/glyph verification, and exposes `native_office_render_verified`
     at BOTH top-level and `metrics.native_office_render_verified`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from PIL import Image  # type: ignore
from pptx import Presentation  # type: ignore
from pptx.enum.shapes import MSO_SHAPE_TYPE  # type: ignore

from deck_builder import (
    MIN_BODY_PT,
    MIN_TABLE_PT,
    MIN_TITLE_PT,
    choose_fitting_font_pt,
    emu_to_pt,
    measure_native_table_fit,
)
from deck_planner import GENERIC_TOPIC_TITLES
from source_ingestor import (
    NUMERIC_FACT_RE,
    _iter_shapes_with_transforms,
    extract_notes_text,
    inspect_pptx,
    normalize_unit_token,
    parse_a1_coord,
)

STRUCTURAL_LABEL_RE = re.compile(
    r"(?:Fig(?:ure)?\.?|Table|Tab\.?|Section|Sec\.?|Slide|Step|Stage|Phase|Part|Eq(?:uation)?\.?|图|表|第|章节|页|公式)\s*\d+(?:\.\d+)?",
    re.IGNORECASE,
)
NOTES_HEADER_RE = re.compile(r"^\[Slide\s+\d+/\d+[^\]]*\]\s*", re.IGNORECASE)
DECREASE_CUE_RE = re.compile(
    r"(?:drop|decrease|reduce|reduction|decline|loss|lower|fall|degrad|down\s+by|下降|降低|减少|衰减|回落|缩减|损耗)",
    re.IGNORECASE,
)
INCREASE_CUE_RE = re.compile(
    r"(?:gain|increase|improve|boost|higher|rise|outperform|up\s+by|exceed|提升|增加|提高|增长|优于|超出)",
    re.IGNORECASE,
)

UNIT_CONVERSIONS: dict[tuple[str, str], Decimal] = {
    ("s", "ms"): Decimal("1000"),
    ("ms", "s"): Decimal("0.001"),
    ("us", "ms"): Decimal("0.001"),
    ("ms", "us"): Decimal("1000"),
    ("nm", "um"): Decimal("0.001"),
    ("um", "nm"): Decimal("1000"),
    ("mm", "cm"): Decimal("0.1"),
    ("cm", "mm"): Decimal("10"),
    ("gb", "mb"): Decimal("1000"),
    ("mb", "gb"): Decimal("0.001"),
}


def _to_decimal(num_str: str | float | int) -> Decimal | None:
    s = str(num_str).strip().replace(",", "").replace("−", "-")
    if not s:
        return None
    if s.startswith("."):
        s = "0" + s
    elif s.startswith("-."):
        s = "-0" + s[1:]
    elif s.startswith("+."):
        s = "+0" + s[1:]
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _norm_cmp(cmp_str: str) -> str:
    s = (cmp_str or "").strip()
    return {"≤": "<=", "≥": ">=", "==": "="}.get(s, s)


def _clean_str(val: Any) -> str:
    if val is None or isinstance(val, bool):
        return ""
    return str(val).strip()


def _char_ngrams(text: str, n: int = 3) -> set[str]:
    clean = re.sub(r"[\s\W_]+", "", text.lower())
    if len(clean) < n:
        return {clean} if clean else set()
    return {clean[i : i + n] for i in range(len(clean) - n + 1)}


def _strip_structural_labels(text: str) -> str:
    return STRUCTURAL_LABEL_RE.sub(" ", text)


def _rect_intersection_area(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ax0, ay0, aw, ah = a
    bx0, by0, bw, bh = b
    ix0 = max(ax0, bx0)
    iy0 = max(ay0, by0)
    ix1 = min(ax0 + aw, bx0 + bw)
    iy1 = min(ay0 + ah, by0 + bh)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    return (ix1 - ix0) * (iy1 - iy0)


def _is_background_or_container_decor(shp: Any, slide_area_pt2: float) -> bool:
    """Detect intentional non-text background cards/callouts so layered graphics aren't flagged as collisions."""
    if shp.has_table or getattr(shp, "has_chart", False) or shp.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(shp, "image"):
        return False
    has_txt = bool(shp.has_text_frame and shp.text_frame.text.strip())
    if not has_txt:
        return True
    area = emu_to_pt(shp.width) * emu_to_pt(shp.height)
    if area > slide_area_pt2 * 0.55 and not shp.is_placeholder:
        return True
    return False


class SourceBundleIndex:
    """Exact locator & cell/tolerance resolver over `source_bundle.json`."""

    def __init__(self, bundle: dict[str, Any] | None, audited_pptx_name: str) -> None:
        self.has_bundle = isinstance(bundle, dict)
        self.bundle = bundle or {}
        self.known_sources: dict[str, dict[str, Any]] = {}
        self.documents_by_id: dict[str, dict[str, Any]] = {}
        self.tables_by_id: dict[str, dict[str, Any]] = {}
        self.pptx_by_id: dict[str, dict[str, Any]] = {}
        self.all_facts: list[dict[str, Any]] = list(self.bundle.get("verbatim_facts", []))
        self.facts_by_source: dict[str, list[dict[str, Any]]] = {}
        # Exact paired error column map: (source_id, sheet_name_low, phys_row, metric_col_header_low) -> set[Decimal]
        self.cell_paired_tolerances: dict[tuple[str, str, str, str], set[Decimal]] = {}

        if not self.has_bundle:
            return

        for inv in self.bundle.get("source_inventory", []):
            if inv.get("status") in {"ingested", "inspected"}:
                sid = _clean_str(inv.get("source_id"))
                p_name = Path(_clean_str(inv.get("path") or sid)).name
                if sid:
                    self.known_sources[sid] = inv
                    self.known_sources.setdefault(sid.lower(), inv)
                if p_name:
                    self.known_sources.setdefault(p_name, inv)
                    self.known_sources.setdefault(p_name.lower(), inv)

        for d in self.bundle.get("documents", []):
            sid = _clean_str(d.get("source_id"))
            self.documents_by_id[sid] = d
            self.documents_by_id.setdefault(Path(sid).name, d)

        for t in self.bundle.get("tables", []):
            sid = _clean_str(t.get("source_id"))
            self.tables_by_id[sid] = t
            self.tables_by_id.setdefault(Path(sid).name, t)
            self._index_table_tolerances(sid, t)

        for p in self.bundle.get("pptx_files", []):
            fn = _clean_str(p.get("file_name"))
            self.pptx_by_id[fn] = p

        for f in self.all_facts:
            sid = _clean_str(f.get("source_id"))
            self.facts_by_source.setdefault(sid, []).append(f)
            bname = Path(sid).name
            if bname != sid:
                self.facts_by_source.setdefault(bname, []).append(f)

    def _index_table_tolerances(self, sid: str, tbl_rec: dict[str, Any]) -> None:
        err_kw = ("err", "sd", "std", "ci", "sem", "uncertainty", "误差", "标准差")
        for sh in tbl_rec.get("sheets", []):
            sname_low = _clean_str(sh.get("sheet_name")).lower()
            cols = [str(c) for c in sh.get("columns", [])]
            err_col_indices = [ci for ci, ch in enumerate(cols) if any(k in ch.lower() for k in err_kw)]
            if not err_col_indices:
                continue

            # Map each error column ONLY to its paired metric column (stem match or immediate left metric column)
            err_to_metric_cols: dict[int, list[str]] = {}
            for e_ci in err_col_indices:
                eh_low = cols[e_ci].lower()
                paired_metrics: list[str] = []
                for m_ci, mh in enumerate(cols):
                    if m_ci in err_col_indices or m_ci == 0:
                        continue
                    mh_stem = re.sub(r"[\s_()%\[\]]+", "", mh.lower())
                    if mh_stem and len(mh_stem) >= 2 and mh_stem in re.sub(r"[\s_()%\[\]]+", "", eh_low):
                        paired_metrics.append(mh.lower())
                if not paired_metrics and e_ci > 0 and (e_ci - 1) not in err_col_indices:
                    paired_metrics.append(cols[e_ci - 1].lower())
                err_to_metric_cols[e_ci] = paired_metrics

            for r in sh.get("rows", []):
                phys_r = str(r.get("_row") or r.get(cols[0], "") if cols else "")
                r_lbl = _clean_str(r.get(cols[0])) if cols else ""
                for e_ci, m_headers in err_to_metric_cols.items():
                    raw_ev = _clean_str(r.get(cols[e_ci]))
                    dec_ev = _to_decimal(re.sub(r"^[±+\-\s]+", "", raw_ev))
                    if dec_ev is None:
                        continue
                    for mh_low in m_headers:
                        for row_key in {phys_r, r_lbl}:
                            if row_key:
                                self.cell_paired_tolerances.setdefault((sid, sname_low, row_key, mh_low), set()).add(abs(dec_ev))
                                bname = Path(sid).name
                                if bname != sid:
                                    self.cell_paired_tolerances.setdefault((bname, sname_low, row_key, mh_low), set()).add(abs(dec_ev))

    def resolve_source_id(self, raw_source_file: str) -> str | None:
        sf = _clean_str(raw_source_file)
        if not sf:
            return None
        for cand in (sf, sf.lower(), Path(sf).name, Path(sf).name.lower()):
            if cand in self.known_sources:
                return _clean_str(self.known_sources[cand].get("source_id") or Path(sf).name)
        return None

    def resolve_locator(self, raw_source_file: str, raw_locator: str) -> tuple[bool, str, list[dict[str, Any]]]:
        """Verify `(source_file, locator)` exists in ingested bundle and return scoped `verbatim_facts`."""
        if not self.has_bundle:
            return True, "no_bundle", []
        sid = self.resolve_source_id(raw_source_file)
        if sid is None:
            return False, f"unknown source_file '{raw_source_file}' (not in source_inventory)", []

        loc = _clean_str(raw_locator)
        if not loc:
            return False, "empty locator", []

        # Strip optional leading source filename prefix e.g. `paper.pdf#p2` -> `p2` or `data.xlsx#Sheet1!B3` -> `Sheet1!B3`
        sub_loc = loc
        for pfx in (sid, Path(sid).name, raw_source_file, Path(raw_source_file).name):
            if pfx and sub_loc.lower().startswith(pfx.lower()):
                rem = sub_loc[len(pfx) :].lstrip("#!:")
                if rem:
                    sub_loc = rem
                break

        # 1. Data table source (`.xlsx`, `.csv`, `.tsv`, `.json`)
        if sid in self.tables_by_id or Path(sid).name in self.tables_by_id:
            tbl = self.tables_by_id.get(sid) or self.tables_by_id[Path(sid).name]
            sheets = tbl.get("sheets", [])
            t_facts = self.facts_by_source.get(sid, [])

            # Check `Sheet!A1` or `Sheet!A1:C5` or bare `A1` / `A1:C5`
            sheet_part: str | None = None
            cell_part = sub_loc
            if "!" in sub_loc:
                sh_raw, cell_part = sub_loc.split("!", 1)
                sheet_part = sh_raw.strip().strip("'")
                # Strip trailing annotation like `C14(Ours:Accuracy)` -> `C14`
                cell_part = cell_part.split("(", 1)[0].strip()

            target_sheet = None
            if sheet_part:
                target_sheet = next(
                    (s for s in sheets if s["sheet_name"].lower() == sheet_part.lower()),
                    None,
                )
                if target_sheet is None:
                    return False, f"nonexistent worksheet '{sheet_part}' in {sid} (available: {[s['sheet_name'] for s in sheets]})", []
            elif len(sheets) == 1:
                target_sheet = sheets[0]

            clean_cell_token = cell_part.split("(", 1)[0].strip()
            a1_range_m = re.match(r"^([A-Za-z]{1,3}\d+)(?::([A-Za-z]{1,3}\d+))?$", clean_cell_token)
            if a1_range_m:
                if target_sheet is None:
                    return False, f"ambiguous A1 locator '{loc}' on multi-sheet workbook {sid} without worksheet name", []
                c_start = parse_a1_coord(a1_range_m.group(1))
                c_end = parse_a1_coord(a1_range_m.group(2)) if a1_range_m.group(2) else c_start
                if not c_start or not c_end:
                    return False, f"invalid A1 coordinate '{clean_cell_token}'", []
                r0, col0 = min(c_start[0], c_end[0]), min(c_start[1], c_end[1])
                r1, col1 = max(c_start[0], c_end[0]), max(c_start[1], c_end[1])
                max_col = len(target_sheet.get("columns", [])) - 1
                valid_phys_rows = {int(r.get("_row", idx + 2)) for idx, r in enumerate(target_sheet.get("rows", []))}
                hdr_row = int(target_sheet.get("header_row", 1))
                valid_all_rows = valid_phys_rows | {hdr_row}
                if col0 > max_col or col1 > max_col or not any(r0 <= pr <= r1 for pr in valid_all_rows):
                    return False, f"A1 locator '{sub_loc}' out of bounds in {sid}#{target_sheet['sheet_name']}", []

                sname_low = target_sheet["sheet_name"].lower()
                scoped = []
                for f in t_facts:
                    if _clean_str(f.get("sheet_name")).lower() != sname_low:
                        continue
                    fa1 = parse_a1_coord(_clean_str(f.get("cell_a1")))
                    if fa1 and r0 <= fa1[0] <= r1 and col0 <= fa1[1] <= col1:
                        scoped.append(f)
                return True, f"{sid}#{target_sheet['sheet_name']}!{clean_cell_token}", scoped

            # Check `row=<label>` or sheet-name or header/row substring
            row_m = re.search(r"row\s*=\s*([^,&;#]+)", sub_loc, re.IGNORECASE)
            if row_m:
                needle_r = row_m.group(1).strip().lower()
                scoped_r = [
                    f for f in t_facts
                    if (target_sheet is None or _clean_str(f.get("sheet_name")).lower() == target_sheet["sheet_name"].lower())
                    and needle_r in _clean_str(f.get("row_label")).lower()
                ]
                if not scoped_r:
                    return False, f"row '{row_m.group(1)}' not found in {sid}", []
                return True, f"{sid}#row={row_m.group(1)}", scoped_r

            if target_sheet is not None:
                sname_low = target_sheet["sheet_name"].lower()
                return True, f"{sid}#{target_sheet['sheet_name']}", [f for f in t_facts if _clean_str(f.get("sheet_name")).lower() == sname_low]

            # Match sheet name or column/row token inside `sub_loc`
            sh_hit = next((s for s in sheets if s["sheet_name"].lower() in sub_loc.lower()), None)
            if sh_hit is not None:
                sl = sh_hit["sheet_name"].lower()
                return True, f"{sid}#{sh_hit['sheet_name']}", [f for f in t_facts if _clean_str(f.get("sheet_name")).lower() == sl]

            if any(tok in sub_loc.lower() for tok in ("all", "table", "main", "csv", "json", Path(sid).stem.lower())):
                return True, sid, t_facts
            return False, f"unresolvable table locator '{loc}' in {sid}", []

        # 2. Document source (`.pdf`, `.md`, `.tex`, `.txt`)
        if sid in self.documents_by_id or Path(sid).name in self.documents_by_id:
            doc = self.documents_by_id.get(sid) or self.documents_by_id[Path(sid).name]
            d_facts = self.facts_by_source.get(sid, [])

            if doc.get("kind") == "pdf":
                page_cnt = int(doc.get("page_count") or 0)

                def _facts_for_pdf_page(pn: int) -> list[dict[str, Any]]:
                    pat = re.compile(rf"#(?:page={pn}(?:[:!\b]|$)|(?:Table_)?p{pn}(?:[_:\b]|$))", re.IGNORECASE)
                    return [f for f in d_facts if pat.search(_clean_str(f.get("locator")))]

                # Check PDF structured table locator e.g. `p2_table1`, `page=2:table=1`, `Table_p2_1`, or `!B2`
                tbl_m = re.search(r"(?:(Table_p(\d+)_(\d+))|(p(\d+)_table(\d+))|(?:page=(\d+):table=(\d+)))(?:!([A-Za-z]{1,3}\d+))?", sub_loc, re.IGNORECASE)
                if tbl_m:
                    if tbl_m.group(1):
                        p_n, t_n = int(tbl_m.group(2)), int(tbl_m.group(3))
                    elif tbl_m.group(4):
                        p_n, t_n = int(tbl_m.group(5)), int(tbl_m.group(6))
                    else:
                        p_n, t_n = int(tbl_m.group(7)), int(tbl_m.group(8))
                    cell_tok = tbl_m.group(9)
                    tid_canon = f"p{p_n}_table{t_n}"
                    ptbl = next(
                        (t for t in doc.get("pdf_tables", []) if t["table_id"].lower() in {tid_canon.lower(), f"table_p{p_n}_{t_n}"}),
                        None,
                    )
                    if ptbl is None:
                        return False, f"PDF table '{tid_canon}' not found in {sid}", []
                    scoped = [
                        f for f in d_facts
                        if (f"page={p_n}:table={t_n}" in _clean_str(f.get("locator")).lower() or tid_canon.lower() in _clean_str(f.get("locator")).lower())
                        and (not cell_tok or _clean_str(f.get("cell_a1")).upper() == cell_tok.upper())
                    ]
                    if cell_tok and not scoped:
                         parsed_c = parse_a1_coord(cell_tok)
                         max_r = int(ptbl.get("row_count", 0)) + 1
                         max_c = len(ptbl.get("headers", [])) - 1
                         if not parsed_c or parsed_c[0] > max_r or parsed_c[1] > max_c:
                             return False, f"Cell '{cell_tok}' out of bounds in {sid}#{tid_canon}", []
                    return True, f"{sid}#{tid_canon}", scoped

                # Check block ID `p2_b4` or `page=2:block=4`
                blk_m = re.search(r"(?:\bp(\d+)_b(\d+)\b|page=(\d+):block=(\d+))", sub_loc, re.IGNORECASE)
                if blk_m:
                    p_num = int(blk_m.group(1) or blk_m.group(3))
                    b_num = int(blk_m.group(2) or blk_m.group(4))
                    bid = f"p{p_num}_b{b_num}"
                    bloc_canon = f"page={p_num}:block={b_num}"
                    if not (1 <= p_num <= page_cnt):
                        return False, f"page {p_num} out of range (1..{page_cnt}) in {sid}", []
                    pg_obj = doc["pages"][p_num - 1]
                    pg_blocks = pg_obj.get("blocks", [])
                    if pg_blocks and not any(b.get("block_id", "").lower() == bid.lower() for b in pg_blocks):
                        return False, f"block '{bid}' not found on page {p_num} of {sid}", []
                    return True, f"{sid}#{bloc_canon}", [
                        f for f in d_facts
                        if bloc_canon.lower() in _clean_str(f.get("locator")).lower() or f"#{bid}".lower() in _clean_str(f.get("locator")).lower()
                    ]

                # Check page number `p2`, `page 2`, `page=2`, `p.2`
                pg_m = re.search(r"(?:^|[#:\s,])(?:page\s*=?\s*|p\.?\s*)(\d+)\b", sub_loc, re.IGNORECASE)
                if pg_m:
                    p_num = int(pg_m.group(1))
                    if not (1 <= p_num <= page_cnt):
                        return False, f"page {p_num} out of range (1..{page_cnt}) in {sid}", []
                    return True, f"{sid}#page={p_num}", _facts_for_pdf_page(p_num)

                # Check caption / figure / table / section title anchor
                fig_m = re.search(r"(?:fig(?:ure)?\.?|table|tab\.?|图|表)\s*(\d+[A-Za-z]?)", sub_loc, re.IGNORECASE)
                if fig_m:
                    anch_low = fig_m.group(0).lower().replace(".", "")
                    cap_hit = next(
                        (
                            c for c in doc.get("captions", [])
                            if anch_low in (str(c.get("label", "")) + " " + str(c.get("caption", "")) + " " + str(c.get("text", ""))).lower().replace(".", "")
                        ),
                        None,
                    )
                    ptbl_hit = next((t for t in doc.get("pdf_tables", []) if f"table{fig_m.group(1)}" in t["table_id"].lower()), None)
                    if cap_hit is None and ptbl_hit is None:
                        return False, f"caption/table '{fig_m.group(0)}' not found in {sid}", []
                    p_num = int(cap_hit["page"]) if cap_hit else int(ptbl_hit["page"])
                    return True, f"{sid}#page={p_num}", _facts_for_pdf_page(p_num)

                # Check section heading match
                sec_hit = next((s for s in doc.get("sections", []) if sub_loc.lower() in str(s.get("heading", "")).lower()), None)
                if sec_hit:
                    p_num = int(sec_hit.get("page", 1))
                    return True, f"{sid}#page={p_num}", _facts_for_pdf_page(p_num) or d_facts

                return False, f"unresolvable PDF locator '{loc}' in {sid}", []

            # Text / Markdown / LaTeX source
            line_cnt = int(doc.get("line_count") or len(doc.get("lines", [])) or 999999)
            ln_m = re.search(r"(?:^|[#:\s])(?:line|L)\s*(\d+)", sub_loc, re.IGNORECASE)
            if ln_m:
                l_num = int(ln_m.group(1))
                if not (1 <= l_num <= line_cnt):
                    return False, f"line {l_num} out of range (1..{line_cnt}) in {sid}", []
                return True, sid, d_facts

            # Check section heading or substring in text document
            secs = [str(s.get("heading", "") if isinstance(s, dict) else s).lower() for s in doc.get("sections", [])]
            needle_s = sub_loc.lstrip("#").strip().lower()
            full_preview = " ".join(str(b.get("text", "")) for b in doc.get("blocks", doc.get("pages", []))).lower()
            if (
                not secs
                or any(needle_s in sh or sh in needle_s for sh in secs)
                or needle_s in full_preview
                or any(k in needle_s for k in ("abstract", "intro", "method", "result", "table", "ablation", "conclusion", "sec", "all", Path(sid).stem.lower()))
            ):
                return True, sid, d_facts
            return False, f"locator '{loc}' not found in text document {sid}", []

        # 3. Starting PPTX or standalone image source
        if sid in self.pptx_by_id or Path(sid).name in self.pptx_by_id:
            p_rec = self.pptx_by_id.get(sid) or self.pptx_by_id[Path(sid).name]
            p_facts = self.facts_by_source.get(sid, [])
            sid_m = re.search(r"slide_id\s*=\s*(\d+)", sub_loc, re.IGNORECASE)
            if sid_m:
                want_sid = int(sid_m.group(1))
                if not any(int(s["slide_id"]) == want_sid for s in p_rec.get("slides", [])):
                    return False, f"slide_id={want_sid} not found in {sid}", []
                scoped_p = [f for f in p_facts if f"slide_id={want_sid}:" in _clean_str(f.get("locator"))]
                return True, f"{sid}#slide_id={want_sid}", scoped_p
            snum_m = re.search(r"(?:^|[#:\s])(?:slide\s*=?\s*|s|p)(\d+)\b", sub_loc, re.IGNORECASE)
            if snum_m:
                want_num = int(snum_m.group(1))
                if not any(int(s["slide_number"]) == want_num for s in p_rec.get("slides", [])):
                    return False, f"slide={want_num} not found in {sid}", []
                scoped_p = [f for f in p_facts if f":slide={want_num}" in _clean_str(f.get("locator"))]
                return True, f"{sid}#slide={want_num}", scoped_p
            return True, f"{sid}#{sub_loc}", p_facts

        return True, sid, self.facts_by_source.get(sid, [])


def audit_deck(
    pptx_path: Path,
    source_bundle_path: Path | None = None,
    evidence_map_path: Path | None = None,
    render_manifest_path: Path | None = None,
    target_slide_count: int | None = None,
    expected_template_master_hashes: list[str] | None = None,
    expected_template_pptx: Path | None = None,
    claim_ledger_path: Path | None = None,
    modified_slide_ids: set[int] | None = None,
) -> dict[str, Any]:
    prs = Presentation(str(pptx_path))
    deck_inspected = inspect_pptx(pptx_path)
    w_pt = emu_to_pt(prs.slide_width)
    h_pt = emu_to_pt(prs.slide_height)
    slide_area_pt2 = max(1.0, w_pt * h_pt)
    slide_count = len(prs.slides)
    pptx_sha256 = hashlib.sha256(pptx_path.read_bytes()).hexdigest()

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    bundle_data: dict[str, Any] | None = None
    if source_bundle_path and source_bundle_path.is_file():
        bundle_data = json.loads(source_bundle_path.read_text(encoding="utf-8"))
    sb_idx = SourceBundleIndex(bundle_data, pptx_path.name)

    # Discover optional `claim_ledger.json`
    claim_ledger_doc: dict[str, Any] | None = None
    for cl_cand in [claim_ledger_path, pptx_path.parent / "claim_ledger.json"]:
        if cl_cand and cl_cand.is_file():
            try:
                claim_ledger_doc = json.loads(cl_cand.read_text(encoding="utf-8"))
                break
            except Exception as exc:
                errors.append({"gate": "evidence_traceability_coverage", "detail": f"Invalid claim_ledger.json: {exc}"})

    # Gate 1 & Gate 3: Slide Count & Full Master+Layout+Theme Template Fingerprint Verification
    if target_slide_count is not None and slide_count != target_slide_count:
        errors.append({
            "gate": "slide_count_and_structure",
            "detail": f"Deck has {slide_count} slides, but frozen target_slide_count={target_slide_count}.",
        })

    master_fingerprint_preserved = True
    if len(prs.slide_masters) < 1:
        master_fingerprint_preserved = False
        errors.append({"gate": "template_and_font_hierarchy", "detail": "Deck is missing slide_masters."})
    else:
        if expected_template_pptx and expected_template_pptx.is_file():
            tpl_info = inspect_pptx(expected_template_pptx)
            exp_m = [m["master_xml_sha256"] for m in tpl_info["masters"]]
            act_m = [m["master_xml_sha256"] for m in deck_inspected["masters"]]
            exp_t = [m["theme"].get("theme_sha256") for m in tpl_info["masters"]]
            act_t = [m["theme"].get("theme_sha256") for m in deck_inspected["masters"]]
            exp_l = [l["layout_xml_sha256"] for l in tpl_info["layouts"]]
            act_l = [l["layout_xml_sha256"] for l in deck_inspected["layouts"]]
            if exp_m != act_m or exp_t != act_t or exp_l != act_l:
                master_fingerprint_preserved = False
                errors.append({
                    "gate": "template_and_font_hierarchy",
                    "detail": (
                        f"Deck template fingerprint diverges from '{expected_template_pptx.name}' "
                        f"(masters_ok={exp_m == act_m}, themes_ok={exp_t == act_t}, layouts_ok={exp_l == act_l})."
                    ),
                })
        elif expected_template_master_hashes:
            actual_m_hashes = [m["master_xml_sha256"] for m in deck_inspected["masters"]]
            if actual_m_hashes != expected_template_master_hashes:
                master_fingerprint_preserved = False
                errors.append({
                    "gate": "template_and_font_hierarchy",
                    "detail": "Deck slide_masters XML hashes diverge from the required template.pptx master hashes.",
                })

    # Gate 7 (Part 1): Parse & strictly validate `slide_evidence_map.json` + `claim_ledger.json` locators & deltas BEFORE numeric pass!
    evidence_coverage = 0.0
    primary_scientific_coverage = 0.0
    slide_scoped_facts: dict[int, list[dict[str, Any]]] = {}
    slide_verified_deltas: dict[int, list[dict[str, Any]]] = {}
    slide_has_lineage_only: set[int] = set()
    actual_sid_by_num = {idx: int(s.slide_id) for idx, s in enumerate(prs.slides, start=1)}
    num_by_actual_sid = {int(s.slide_id): idx for idx, s in enumerate(prs.slides, start=1)}

    def _register_and_verify_delta_claim(s_num: int, rec: dict[str, Any], origin_label: str) -> None:
        ops = rec.get("delta_operands") or rec.get("comparison_operands")
        if not isinstance(ops, list) or len(ops) != 2:
            return
        default_sf = _clean_str(rec.get("source_file"))
        resolved_vals: list[tuple[Decimal, str, dict[str, Any]]] = []
        for op_item in ops:
            if isinstance(op_item, dict):
                osf = _clean_str(op_item.get("source_file")) or default_sf
                oloc = _clean_str(op_item.get("locator"))
            else:
                osf = default_sf
                oloc = _clean_str(op_item)
            ok, msg, facts = sb_idx.resolve_locator(osf, oloc)
            if not ok or not facts:
                errors.append({
                    "gate": "verbatim_numeric_and_unit_guard",
                    "issue_type": "invalid_delta_operand_locator",
                    "slide": s_num,
                    "detail": f"Slide {s_num} ({origin_label}) delta operand '{osf}#{oloc}' failed to resolve ({msg}).",
                })
                return
            num_facts = [f for f in facts if not f.get("is_ratio") and _to_decimal(f.get("normalized_number", "")) is not None]
            if not num_facts:
                errors.append({
                    "gate": "verbatim_numeric_and_unit_guard",
                    "issue_type": "non_numeric_delta_operand",
                    "slide": s_num,
                    "detail": f"Slide {s_num} ({origin_label}) delta operand '{osf}#{oloc}' contains no scalar number.",
                })
                return
            f0 = num_facts[0]
            dec_v = _to_decimal(f0["normalized_number"])
            assert dec_v is not None
            resolved_vals.append((dec_v, normalize_unit_token(_clean_str(f0.get("unit"))), f0))

        (d0, u0, f0), (d1, u1, f1) = resolved_vals
        if u0 and u1 and u0 != u1:
            errors.append({
                "gate": "verbatim_numeric_and_unit_guard",
                "issue_type": "incompatible_delta_operand_units",
                "slide": s_num,
                "detail": f"Slide {s_num} ({origin_label}) subtracts incompatible units '{u0}' and '{u1}'.",
            })
            return

        base_unit = u0 or u1
        delta_mode = _clean_str(rec.get("delta_mode") or "difference").lower()
        if delta_mode == "relative_percent":
            if d1 == 0:
                errors.append({
                    "gate": "verbatim_numeric_and_unit_guard",
                    "issue_type": "zero_baseline_relative_delta",
                    "slide": s_num,
                    "detail": f"Slide {s_num} ({origin_label}) computes relative_percent against zero baseline.",
                })
                return
            exact_d = (d0 - d1) / abs(d1) * Decimal("100")
            allowed_u = {"%"}
        else:
            exact_d = d0 - d1
            allowed_u = {"%", "pp"} if base_unit == "%" else ({base_unit} if base_unit else {""})

        # Check authored claim value if explicitly specified on `rec`
        if rec.get("value") is not None:
            claimed_dec = _to_decimal(rec["value"])
            claimed_u = normalize_unit_token(_clean_str(rec.get("unit")))
            tol_cmp = Decimal("0.05") if delta_mode == "relative_percent" else Decimal("1e-6")
            if claimed_dec is None or abs(claimed_dec - exact_d) > tol_cmp:
                errors.append({
                    "gate": "verbatim_numeric_and_unit_guard",
                    "issue_type": "delta_value_or_direction_mismatch",
                    "slide": s_num,
                    "detail": (
                        f"Slide {s_num} ({origin_label}) claimed delta {rec.get('value')!r} != exact operand difference "
                        f"{d0} - {d1} = {exact_d} (check operand order and sign!)."
                    ),
                })
                return
            if claimed_u and allowed_u != {""} and claimed_u not in allowed_u:
                errors.append({
                    "gate": "verbatim_numeric_and_unit_guard",
                    "issue_type": "delta_unit_mismatch",
                    "slide": s_num,
                    "detail": f"Slide {s_num} ({origin_label}) delta unit '{claimed_u}' incompatible with allowed {sorted(allowed_u)}.",
                })
                return

        slide_verified_deltas.setdefault(s_num, []).append({
            "decimal_value": exact_d,
            "allowed_units": allowed_u,
            "metric": _clean_str(rec.get("metric") or f0.get("column_header")),
        })

    expected_slide_set = set(range(1, slide_count + 1))
    if evidence_map_path and evidence_map_path.is_file():
        ev_doc = json.loads(evidence_map_path.read_text(encoding="utf-8"))
        ev_hash = _clean_str(ev_doc.get("pptx_sha256"))
        if not ev_hash:
            errors.append({
                "gate": "evidence_traceability_coverage",
                "detail": "slide_evidence_map.json is missing required pptx_sha256 binding.",
            })
        elif ev_hash != pptx_sha256:
            errors.append({
                "gate": "evidence_traceability_coverage",
                "detail": "slide_evidence_map.json pptx_sha256 does not match audited PPTX file (stale evidence map).",
            })

        ev_slides = ev_doc.get("slides", [])
        seen_slide_nums: set[int] = set()
        valid_mapped_nums: set[int] = set()
        primary_mapped_nums: set[int] = set()

        for i, s_ev in enumerate(ev_slides):
            raw_sn = s_ev.get("slide_number")
            if not isinstance(raw_sn, int) or isinstance(raw_sn, bool):
                errors.append({
                    "gate": "evidence_traceability_coverage",
                    "detail": f"slide_evidence_map.json row {i} has invalid slide_number={raw_sn!r}.",
                })
                continue
            s_num = int(raw_sn)
            if s_num not in expected_slide_set:
                errors.append({
                    "gate": "evidence_traceability_coverage",
                    "slide": s_num,
                    "detail": f"slide_evidence_map.json contains out-of-range slide_number={s_num} (valid 1..{slide_count}).",
                })
                continue
            if s_num in seen_slide_nums:
                errors.append({
                    "gate": "evidence_traceability_coverage",
                    "slide": s_num,
                    "detail": f"slide_evidence_map.json contains duplicate entry for slide_number={s_num}.",
                })
                continue
            seen_slide_nums.add(s_num)

            if s_ev.get("slide_id") is not None and int(s_ev["slide_id"]) != actual_sid_by_num[s_num]:
                errors.append({
                    "gate": "evidence_traceability_coverage",
                    "slide": s_num,
                    "detail": f"slide_evidence_map.json slide {s_num} has slide_id={s_ev['slide_id']} != actual PPTX slide_id={actual_sid_by_num[s_num]}.",
                })
                continue

            links = s_ev.get("evidence_links") or []
            valid_links_on_slide = 0
            primary_links_on_slide = 0
            non_figure_claim_links = 0

            for lk in links:
                if not isinstance(lk, dict):
                    continue
                sf = _clean_str(lk.get("source_file"))
                loc = _clean_str(lk.get("locator"))
                if not sf or not loc:
                    continue
                ok, reason, scoped_facts = sb_idx.resolve_locator(sf, loc)
                if not ok:
                    errors.append({
                        "gate": "evidence_traceability_coverage",
                        "slide": s_num,
                        "detail": f"Slide {s_num} evidence link '{sf}#{loc}' failed verification: {reason}.",
                    })
                    continue

                valid_links_on_slide += 1
                slide_scoped_facts.setdefault(s_num, []).extend(scoped_facts)
                _register_and_verify_delta_claim(s_num, lk, f"evidence_link:{lk.get('claim_id') or lk.get('claim_or_element') or 'link'}")

                elem_kind = _clean_str(lk.get("claim_or_element")).lower()
                is_lineage = bool(lk.get("lineage_only")) or elem_kind == "untouched_starting_slide"
                if not is_lineage:
                    primary_links_on_slide += 1
                if elem_kind not in {"figure", "chart", "image"}:
                    non_figure_claim_links += 1

            # Reject figure-only evidence link on a content slide that carries an independent scientific headline or body claim!
            s_insp = deck_inspected["slides"][s_num - 1]
            has_indep_headline_or_bullets = (
                s_num > 1
                and bool(s_insp.get("title", "").strip())
                and (bool(s_insp.get("bullets")) or bool(NUMERIC_FACT_RE.search(_strip_structural_labels(s_insp.get("title", "")))))
            )
            if valid_links_on_slide > 0 and has_indep_headline_or_bullets and non_figure_claim_links == 0:
                errors.append({
                    "gate": "evidence_traceability_coverage",
                    "issue_type": "figure_only_evidence_for_headline_slide",
                    "slide": s_num,
                    "detail": f"Slide {s_num} has an independent headline/body claim ('{s_insp.get('title', '')[:60]}') but its evidence_links cover only a figure.",
                })
            elif valid_links_on_slide > 0:
                valid_mapped_nums.add(s_num)
                if primary_links_on_slide > 0:
                    primary_mapped_nums.add(s_num)
                else:
                    slide_has_lineage_only.add(s_num)

        evidence_coverage = round(len(valid_mapped_nums) / max(1, slide_count), 4)
        primary_scientific_coverage = round(len(primary_mapped_nums) / max(1, slide_count), 4)
        if valid_mapped_nums != expected_slide_set:
            missing = sorted(expected_slide_set - valid_mapped_nums)
            errors.append({
                "gate": "evidence_traceability_coverage",
                "detail": f"slide_evidence_map.json missing verified (source_file + locator) coverage for slides: {missing}.",
            })
    elif evidence_map_path is not None:
        errors.append({
            "gate": "evidence_traceability_coverage",
            "detail": f"Expected slide_evidence_map.json not found at {evidence_map_path}.",
        })

    # Verify explicit `claim_ledger.json` claims if provided
    if isinstance(claim_ledger_doc, dict) and isinstance(claim_ledger_doc.get("claims"), list):
        for cl_idx, cl in enumerate(claim_ledger_doc["claims"], start=1):
            if not isinstance(cl, dict):
                continue
            cid = _clean_str(cl.get("claim_id") or f"claim_{cl_idx}")
            s_num = cl.get("slide_number")
            if s_num is None and cl.get("slide_id") is not None:
                s_num = num_by_actual_sid.get(int(cl["slide_id"]))
            if not isinstance(s_num, int) or s_num not in expected_slide_set:
                errors.append({
                    "gate": "evidence_traceability_coverage",
                    "detail": f"claim_ledger '{cid}' references invalid slide (slide_number={cl.get('slide_number')}, slide_id={cl.get('slide_id')}).",
                })
                continue
            sf = _clean_str(cl.get("source_file"))
            loc = _clean_str(cl.get("locator"))
            ok, reason, scoped = sb_idx.resolve_locator(sf, loc)
            if not ok:
                errors.append({
                    "gate": "evidence_traceability_coverage",
                    "slide": s_num,
                    "detail": f"claim_ledger '{cid}' locator '{sf}#{loc}' failed verification: {reason}.",
                })
                continue
            slide_scoped_facts.setdefault(s_num, []).extend(scoped)
            _register_and_verify_delta_claim(s_num, cl, f"claim_ledger:{cid}")

    checked_numeric_claims = 0
    verified_numeric_claims = 0

    def _compute_scoped_same_column_deltas(s_idx: int, full_slide_text: str) -> list[dict[str, Any]]:
        """Compute directed same-sheet, same-column `Decimal` deltas ONLY when grounded by linked table facts/labels on `s_idx`."""
        out_deltas = list(slide_verified_deltas.get(s_idx, []))
        scoped = slide_scoped_facts.get(s_idx, [])
        if not scoped:
            return out_deltas

        # Group scalar table facts on this slide's linked locators by `(source_id, sheet_name, column_header)`
        by_col: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for f in scoped:
            if f.get("is_ratio") or not f.get("column_header") or not f.get("row_label"):
                continue
            key = (_clean_str(f.get("source_id")), _clean_str(f.get("sheet_name")), _clean_str(f.get("column_header")))
            by_col.setdefault(key, []).append(f)

        low_txt = full_slide_text.lower()
        for (_, _, col_h), col_facts in by_col.items():
            if len(col_facts) < 2 or len(col_facts) > 25:
                continue
            # Deduplicate by `(row_label, normalized_number)`
            uniq: list[tuple[str, Decimal, str]] = []
            seen_u: set[tuple[str, str]] = set()
            for cf in col_facts:
                rl = _clean_str(cf.get("row_label"))
                nn = _clean_str(cf.get("normalized_number"))
                dec = _to_decimal(nn)
                if dec is not None and (rl, nn) not in seen_u:
                    seen_u.add((rl, nn))
                    uniq.append((rl, dec, normalize_unit_token(_clean_str(cf.get("unit")))))

            for i in range(len(uniq)):
                rl_a, dec_a, u_a = uniq[i]
                a_mentioned = (rl_a.lower() in low_txt) or (str(dec_a) in low_txt)
                if not a_mentioned:
                    continue
                for j in range(len(uniq)):
                    if i == j:
                        continue
                    rl_b, dec_b, u_b = uniq[j]
                    b_mentioned = (rl_b.lower() in low_txt) or (str(dec_b) in low_txt)
                    if not b_mentioned:
                        continue
                    # Enforce prose ordering when both row labels appear (`rl_a` outperforms/vs `rl_b` -> `dec_a - dec_b`, NOT reversed!)
                    pos_a = low_txt.find(rl_a.lower()) if rl_a.lower() in low_txt else -1
                    pos_b = low_txt.find(rl_b.lower()) if rl_b.lower() in low_txt else -1
                    if pos_a >= 0 and pos_b >= 0 and pos_a > pos_b:
                        # `rl_b` was subject and `rl_a` was comparator; `i/j` flipped branch handles `(j, i)` in outer loop!
                        continue
                    base_u = u_a or u_b
                    allowed_u = {"%", "pp"} if base_u == "%" else ({base_u} if base_u else {""})
                    out_deltas.append({
                        "decimal_value": dec_a - dec_b,
                        "allowed_units": allowed_u,
                        "metric": col_h,
                    })
        return out_deltas

    def _verify_single_numeric_claim(
        s_idx: int,
        m: re.Match[str],
        context_text: str,
        surface: str,
        inferred_table_header_unit: str = "",
        is_inherited_or_diagram: bool = False,
        scoped_deltas: list[dict[str, Any]] | None = None,
    ) -> None:
        nonlocal checked_numeric_claims, verified_numeric_claims
        raw_n = m.group("num").replace("−", "-")
        var_name = _clean_str(m.group("var"))
        cmp_tok = _norm_cmp(_clean_str(m.group("cmp") or m.group("cmp_only")))
        tol = _clean_str(m.group("tol"))
        tol_num = _clean_str(m.group("tol_num"))
        raw_unit_str = _clean_str(m.group("unit"))
        unit = normalize_unit_token(raw_unit_str) or normalize_unit_token(inferred_table_header_unit)
        unit_from_table_hdr = (not normalize_unit_token(raw_unit_str)) and bool(normalize_unit_token(inferred_table_header_unit))

        clean_n = raw_n.replace(",", "")
        explicit_sign = "+" if clean_n.startswith("+") else ("-" if clean_n.startswith("-") else "")
        is_ratio = "/" in clean_n

        dec_val: Decimal | None = None
        if is_ratio:
            n_p, d_p = clean_n.split("/", 1)
            dn, dd = _to_decimal(n_p), _to_decimal(d_p)
            if dn is None or dd is None:
                return
            dec_val = (dn / dd) if dd != 0 else dn
        else:
            dec_val = _to_decimal(clean_n)
            if dec_val is None:
                return

        # Skip bare single-digit prose list counters (0..9) ONLY when lacking variable, comparator, decimal, unit, sign, or tolerance
        if (
            not is_ratio
            and "." not in clean_n
            and not explicit_sign
            and not unit
            and not tol
            and not var_name
            and not cmp_tok
            and Decimal("0") <= dec_val <= Decimal("9")
        ):
            return

        if is_inherited_or_diagram:
            warnings.append({
                "gate": "verbatim_numeric_and_unit_guard",
                "issue_type": "unbound_inherited_or_diagram_number",
                "slide": s_idx,
                "surface": surface,
                "detail": f"Slide {s_idx} ({surface}) contains inherited/diagram number '{raw_n}{unit}' not bound to an active edited claim.",
            })
            return

        checked_numeric_claims += 1
        local_before = context_text[max(0, m.start() - 32) : m.start()]
        local_after = context_text[m.end() : min(len(context_text), m.end() + 24)]
        local_prose = f"{local_before} {local_after}"
        has_decrease_cue = bool(DECREASE_CUE_RE.search(local_prose))
        has_increase_cue = bool(INCREASE_CUE_RE.search(local_prose))

        # Prefer slide's locator-scoped facts first; only check broader bundle facts if slide has no scoped facts
        scoped_facts = slide_scoped_facts.get(s_idx, [])
        candidate_facts = scoped_facts if scoped_facts else sb_idx.all_facts

        def _var_compatible(fact_rec: dict[str, Any]) -> bool:
            if not is_ratio and fact_rec.get("is_ratio"):
                return False
            if not var_name:
                return True
            v_low = var_name.lower()
            f_var = _clean_str(fact_rec.get("variable") or fact_rec.get("variable_name")).lower()
            if f_var:
                return f_var == v_low
            f_col = _clean_str(fact_rec.get("column_header")).lower()
            f_row = _clean_str(fact_rec.get("row_label")).lower()
            if f_col == v_low or f_row == v_low:
                return True
            return False

        def _cmp_compatible(fact_rec: dict[str, Any]) -> tuple[bool, bool]:
            """Return `(ok, matched_wrong_direction)`."""
            if not cmp_tok:
                return True, False
            f_cmp = _norm_cmp(_clean_str(fact_rec.get("comparator")))
            if not f_cmp:
                if cmp_tok == "=" and _clean_str(fact_rec.get("column_header") or fact_rec.get("row_label")):
                    return True, False
                return False, False
            if f_cmp == cmp_tok:
                return True, False
            if ({cmp_tok, f_cmp} <= {"<", "<="}) or ({cmp_tok, f_cmp} <= {">", ">="}):
                return False, True
            return False, True

        def _unit_and_value_match(fact_rec: dict[str, Any]) -> tuple[bool, bool]:
            """Return `(magnitude_and_unit_ok, unit_mismatch_on_same_digits)`."""
            f_unit = normalize_unit_token(_clean_str(fact_rec.get("unit")))
            if is_ratio:
                if not fact_rec.get("is_ratio"):
                    return False, False
                norm_eq = clean_n.lstrip("+-") == _clean_str(fact_rec.get("normalized_number")).lstrip("+-")
                if not norm_eq:
                    return False, False
                return (unit == f_unit), (unit != f_unit)

            if fact_rec.get("is_ratio"):
                return False, False
            f_dec = _to_decimal(fact_rec.get("normalized_number", ""))
            if f_dec is None:
                return False, False

            same_digits = abs(abs(dec_val) - abs(f_dec)) <= Decimal("1e-9")
            # Exact same unit (Note: `%` NEVER equals `pp` on raw verbatim facts!)
            if unit == f_unit:
                return same_digits, False

            # Deterministic physical unit conversion (e.g. `0.00402 s` -> `4.02 ms`)
            if (f_unit.lower(), unit.lower()) in UNIT_CONVERSIONS:
                conv_factor = UNIT_CONVERSIONS[(f_unit.lower(), unit.lower())]
                if abs(abs(dec_val) - abs(f_dec * conv_factor)) <= Decimal("1e-6"):
                    return True, False

            # Table cell whose column header on the slide supplied the unit, or unitless table cell bound via claim
            if unit_from_table_hdr and not f_unit and same_digits:
                return True, False
            if surface == "slide_table_cell" and not unit and f_unit and same_digits:
                return True, False

            return False, same_digits

        def _sign_ok(fact_rec: dict[str, Any]) -> bool:
            f_dec = _to_decimal(fact_rec.get("normalized_number", "0")) or Decimal("0")
            f_sign = _clean_str(fact_rec.get("explicit_sign"))
            if explicit_sign == "+":
                return f_dec >= Decimal("-1e-9") and f_sign != "-" and not (has_decrease_cue and not has_increase_cue and f_dec < 0)
            if explicit_sign == "-":
                return f_dec <= Decimal("1e-9") and f_sign != "+"
            if f_dec >= Decimal("0"):
                return True  # Magnitude and any unit conversion were already checked above.
            # Source value is negative (`f_dec < 0`), slide wrote unsigned magnitude: require decrease cue & forbid increase cue!
            if has_decrease_cue and not has_increase_cue:
                return True
            return False

        def _tolerance_ok(fact_rec: dict[str, Any]) -> bool:
            if not tol_num:
                return True
            t_dec = _to_decimal(tol_num)
            if t_dec is None:
                return False
            f_tol = _clean_str(fact_rec.get("tolerance_number"))
            if f_tol:
                ft_dec = _to_decimal(f_tol)
                if ft_dec is not None and abs(abs(ft_dec) - abs(t_dec)) <= Decimal("1e-9"):
                    return True
            # Sheet- & metric-column-exact table error column lookup
            sid_f = _clean_str(fact_rec.get("source_id"))
            sname_low = _clean_str(fact_rec.get("sheet_name")).lower()
            col_low = _clean_str(fact_rec.get("column_header")).lower()
            r_lbl = _clean_str(fact_rec.get("row_label"))
            if sid_f and col_low and r_lbl:
                paired_set = sb_idx.cell_paired_tolerances.get((sid_f, sname_low, r_lbl, col_low), set())
                if any(abs(ev - abs(t_dec)) <= Decimal("1e-9") for ev in paired_set):
                    return True
            return False

        saw_var_mismatch = False
        saw_cmp_mismatch = False
        saw_unit_mismatch = False
        saw_sign_mismatch = False
        saw_tol_mismatch = False

        for f in candidate_facts:
            mag_unit_ok, same_digits_wrong_unit = _unit_and_value_match(f)
            if not mag_unit_ok:
                if same_digits_wrong_unit:
                    saw_unit_mismatch = True
                continue
            if not _var_compatible(f):
                saw_var_mismatch = True
                continue
            cmp_ok, wrong_dir = _cmp_compatible(f)
            if not cmp_ok:
                if wrong_dir:
                    saw_cmp_mismatch = True
                continue
            if not _sign_ok(f):
                saw_sign_mismatch = True
                continue
            if not _tolerance_ok(f):
                saw_tol_mismatch = True
                continue

            verified_numeric_claims += 1
            return

        # Pass 2: Check verified directed `Decimal` deltas for this slide (`scoped_deltas`)
        if not tol_num and not is_ratio and scoped_deltas:
            for d_rec in scoped_deltas:
                d_val: Decimal = d_rec["decimal_value"]
                allowed_u: set[str] = d_rec["allowed_units"]
                if abs(abs(dec_val) - abs(d_val)) <= Decimal("1e-6"):
                    if unit not in allowed_u and not (not unit and surface == "slide_table_cell"):
                        saw_unit_mismatch = True
                        continue
                    if explicit_sign == "+" and d_val < Decimal("-1e-9"):
                        saw_sign_mismatch = True
                        continue
                    if explicit_sign == "-" and d_val > Decimal("1e-9"):
                        saw_sign_mismatch = True
                        continue
                    if not explicit_sign:
                        if d_val < Decimal("-1e-9") and (has_increase_cue or not has_decrease_cue):
                            saw_sign_mismatch = True
                            continue
                        if d_val > Decimal("1e-9") and (has_decrease_cue and not has_increase_cue):
                            saw_sign_mismatch = True
                            continue
                    verified_numeric_claims += 1
                    return

        # Pass 3: Scoped impression-rounding diagnostic (ONLY within linked locator facts of matching unit & variable!)
        if unit and "." not in clean_n and not is_ratio and abs(dec_val) >= Decimal("1"):
            for f in scoped_facts:
                if f.get("is_ratio") or not _var_compatible(f):
                    continue
                src_raw = _clean_str(f.get("raw_number"))
                src_u = normalize_unit_token(_clean_str(f.get("unit")))
                f_dec = _to_decimal(f.get("normalized_number", ""))
                if "." in src_raw and src_u == unit and f_dec is not None:
                    if round(float(f_dec)) == int(dec_val):
                        errors.append({
                            "gate": "verbatim_numeric_and_unit_guard",
                            "issue_type": "impression_rounding_detected",
                            "slide": s_idx,
                            "surface": surface,
                            "number_on_slide": f"{raw_n}{unit}",
                            "detail": f"Slide {s_idx} ({surface}) rounded '{raw_n}{unit}' from linked source '{src_raw}{src_u}' ({f.get('locator')}).",
                        })
                        return

        if saw_cmp_mismatch:
            issue_t, msg = "comparator_direction_mismatch", f"reverses or alters source inequality/comparator in '{var_name} {cmp_tok} {raw_n}{unit}'"
        elif saw_tol_mismatch:
            issue_t, msg = "ungrounded_tolerance", f"pairs '{raw_n}' with unverified or cross-column/cross-sheet uncertainty '{tol}{unit}'"
        elif saw_sign_mismatch:
            issue_t, msg = "sign_mismatch", f"reverses the sign or direction of source value/delta for '{raw_n}{unit}'"
        elif saw_unit_mismatch:
            issue_t, msg = "unit_mismatch", f"attaches incompatible unit '{raw_unit_str or unit}' to '{raw_n}'"
        elif saw_var_mismatch:
            issue_t, msg = "variable_identity_mismatch", f"attaches '{raw_n}' to wrong variable/condition '{var_name}'"
        else:
            issue_t, msg = "ungrounded_number", f"number '{raw_n}{unit}' not found at linked source locators"

        errors.append({
            "gate": "verbatim_numeric_and_unit_guard",
            "issue_type": issue_t,
            "slide": s_idx,
            "surface": surface,
            "number_on_slide": f"{var_name}{cmp_tok}{raw_n}{tol}{unit}".strip(),
            "detail": f"Slide {s_idx} ({surface}) {msg}.",
        })

    min_observed_body_font_pt: float | None = None
    max_shape_overlap_ratio = 0.0

    for s_idx, slide in enumerate(prs.slides, start=1):
        sid_now = int(slide.slide_id)
        is_untouched_lineage_slide = (
            (modified_slide_ids is not None and sid_now not in modified_slide_ids)
            or (s_idx in slide_has_lineage_only)
        )
        title_id = slide.shapes.title.shape_id if slide.shapes.title is not None else -1
        title_txt = slide.shapes.title.text.strip() if slide.shapes.title is not None else ""

        if not title_txt:
            for shp, _, cbox in _iter_shapes_with_transforms(slide.shapes):
                if shp.shape_type != MSO_SHAPE_TYPE.GROUP and shp.has_text_frame and cbox[1] < h_pt * 0.20 and shp.text_frame.text.strip():
                    title_txt = shp.text_frame.text.strip().splitlines()[0]
                    break
        if not title_txt:
            errors.append({"gate": "slide_count_and_structure", "slide": s_idx, "detail": "Slide has empty title."})
        elif s_idx > 1 and not is_untouched_lineage_slide and title_txt.lower().strip(" :：.") in GENERIC_TOPIC_TITLES:
            errors.append({
                "gate": "assertion_evidence_and_notes_non_redundancy",
                "slide": s_idx,
                "detail": f"Generic topic title '{title_txt}' violates Assertion-Evidence headline rule.",
            })

        prose_text_chunks: list[str] = []
        diagram_text_chunks: list[str] = []
        table_cells_to_audit: list[tuple[str, str]] = []  # (cell_text, inferred_col_unit)
        chart_values_to_audit: list[str] = []
        body_bullets_concat: list[str] = []
        top_level_boxes: list[tuple[str, tuple[float, float, float, float]]] = []

        for top_shp in slide.shapes:
            tl = emu_to_pt(top_shp.left)
            tt = emu_to_pt(top_shp.top)
            tw = emu_to_pt(top_shp.width)
            th = emu_to_pt(top_shp.height)
            is_footer_top = tt >= h_pt * 0.89 or (
                top_shp.is_placeholder and any(k in str(top_shp.placeholder_format.type) for k in ("FOOTER", "SLIDE_NUMBER", "DATE"))
            )
            if tw > 2.0 and th > 2.0:
                if tl < -4.0 or tt < -4.0 or (tl + tw) > (w_pt + 6.0) or (tt + th) > (h_pt + 6.0):
                    errors.append({
                        "gate": "geometry_overlap_and_aspect_ratio",
                        "slide": s_idx,
                        "shape": top_shp.name,
                        "detail": f"Shape '{top_shp.name}' bleeds outside slide canvas ({tl:.1f},{tt:.1f},{tw:.1f}x{th:.1f}).",
                    })
                if not is_footer_top and not _is_background_or_container_decor(top_shp, slide_area_pt2):
                    if top_shp.has_text_frame and not top_shp.text_frame.text.strip():
                        continue
                    top_level_boxes.append((f"{top_shp.shape_type}:{top_shp.name}", (tl, tt, tw, th)))

        for shp, gpath, cbox in _iter_shapes_with_transforms(slide.shapes):
            if shp.shape_type == MSO_SHAPE_TYPE.GROUP:
                continue
            in_group = "/" in gpath
            _, st, sw, sh = cbox
            is_title = shp.shape_id == title_id
            is_footer_zone = (not in_group) and (
                st >= h_pt * 0.89
                or (shp.is_placeholder and any(k in str(shp.placeholder_format.type) for k in ("FOOTER", "SLIDE_NUMBER", "DATE")))
            )

            # Crop-aware picture aspect ratio check
            if shp.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(shp, "image"):
                try:
                    nat_w, nat_h = shp.image.size
                    cl = float(getattr(shp, "crop_left", 0.0) or 0.0)
                    ct = float(getattr(shp, "crop_top", 0.0) or 0.0)
                    cr = float(getattr(shp, "crop_right", 0.0) or 0.0)
                    cb = float(getattr(shp, "crop_bottom", 0.0) or 0.0)
                    eff_w = max(1.0, nat_w * max(0.05, 1.0 - cl - cr))
                    eff_h = max(1.0, nat_h * max(0.05, 1.0 - ct - cb))
                    nat_ar = eff_w / eff_h
                    placed_ar = sw / max(sh, 1.0)
                    rel_err = abs(placed_ar - nat_ar) / max(nat_ar, 1e-6)
                    if rel_err > 0.035:
                        errors.append({
                            "gate": "geometry_overlap_and_aspect_ratio",
                            "slide": s_idx,
                            "shape": shp.name,
                            "detail": f"Image aspect ratio distorted by {rel_err * 100:.1f}% (placed={placed_ar:.3f}, crop-adjusted native={nat_ar:.3f}).",
                        })
                except Exception:
                    pass

            if shp.has_table:
                tbl_fit_errs = measure_native_table_fit(shp, slide_number=s_idx, floor_pt=MIN_TABLE_PT)
                for tfe in tbl_fit_errs:
                    errors.append({
                        "gate": "text_overflow_and_density",
                        "issue_type": "table_cell_overflow",
                        "slide": s_idx,
                        "shape": shp.name,
                        "detail": tfe["detail"],
                    })
                hdr_units: list[str] = []
                if len(shp.table.rows) > 0:
                    for hc in shp.table.rows[0].cells:
                        ht = hc.text.strip()
                        um = re.search(r"(?:\(|\[|/)(\%|pp|ms|s|GB|MB|dB|Hz)(?:\)|\]|\b)", ht, re.IGNORECASE)
                        hdr_units.append(normalize_unit_token(um.group(1)) if um else "")
                for r_i, row in enumerate(shp.table.rows):
                    for c_i, cell in enumerate(row.cells):
                        if getattr(cell, "is_spanned", False):
                            continue
                        ct_txt = cell.text.strip()
                        if ct_txt and r_i > 0:
                            u_hdr = hdr_units[c_i] if c_i < len(hdr_units) else ""
                            table_cells_to_audit.append((ct_txt, u_hdr))

            if getattr(shp, "has_chart", False):
                try:
                    for ser in shp.chart.series:
                        for v in getattr(ser, "values", []):
                            if v is not None:
                                chart_values_to_audit.append(str(v))
                except Exception:
                    pass

            if shp.has_text_frame:
                paras = [p.text.strip() for p in shp.text_frame.paragraphs if p.text.strip()]
                if not paras:
                    continue
                if not is_footer_zone:
                    if in_group:
                        diagram_text_chunks.extend(paras)
                    else:
                        prose_text_chunks.extend(paras)
                        if not is_title and sh > 34.0:
                            body_bullets_concat.extend(paras)

                max_run_pt = 0.0
                min_run_pt = 999.0
                levels: list[int] = []
                for p in shp.text_frame.paragraphs:
                    if p.text.strip():
                        levels.append(max(0, int(getattr(p, "level", 0) or 0)))
                    for r in p.runs:
                        if r.text.strip() and r.font.size is not None:
                            rpt = emu_to_pt(r.font.size)
                            max_run_pt = max(max_run_pt, rpt)
                            min_run_pt = min(min_run_pt, rpt)

                if min_run_pt < 999.0 and not in_group:
                    if not is_title and not is_footer_zone and sh > 34.0 and s_idx > 1:
                        min_observed_body_font_pt = (
                            round(min_run_pt, 1)
                            if min_observed_body_font_pt is None
                            else min(min_observed_body_font_pt, round(min_run_pt, 1))
                        )
                    if is_title and min_run_pt < 19.5:
                        errors.append({
                            "gate": "template_and_font_hierarchy",
                            "slide": s_idx,
                            "detail": f"Title font size {min_run_pt:.1f}pt is below {MIN_TITLE_PT}pt minimum floor.",
                        })
                    elif not is_title and not is_footer_zone and sh > 34.0 and s_idx > 1 and min_run_pt < 12.5:
                        errors.append({
                            "gate": "template_and_font_hierarchy",
                            "slide": s_idx,
                            "detail": f"Body font size {min_run_pt:.1f}pt is below readable 13-14pt floor.",
                        })

                tf = shp.text_frame
                ml = emu_to_pt(tf.margin_left) if tf.margin_left is not None else 7.2
                mr = emu_to_pt(tf.margin_right) if tf.margin_right is not None else 7.2
                mt = emu_to_pt(tf.margin_top) if tf.margin_top is not None else 3.6
                mb = emu_to_pt(tf.margin_bottom) if tf.margin_bottom is not None else 3.6
                est_pt = max_run_pt if max_run_pt > 0 else (24.0 if is_title else 16.0)

                if not is_footer_zone and not in_group and sw > 20.0 and sh > 16.0:
                    _, fits_box, excess_pt = choose_fitting_font_pt(
                        paras,
                        sw,
                        sh * 1.08 + 4.0,
                        preferred_pt=est_pt,
                        floor_pt=est_pt,
                        line_spacing=1.22 if is_title else 1.28,
                        para_gap_pt=0.0 if is_title else 4.0,
                        horiz_margin_pt=ml + mr + 2.0,
                        vert_margin_pt=mt + mb + 2.0,
                        levels=levels,
                    )
                    if not fits_box and excess_pt > 4.0:
                        errors.append({
                            "gate": "text_overflow_and_density",
                            "slide": s_idx,
                            "shape": shp.name,
                            "detail": f"Wrapped text in '{shp.name}' (@ {est_pt:.1f}pt) overflows box ({sw:.1f}x{sh:.1f}pt) by {excess_pt:.1f}pt.",
                        })

        if s_idx > 1 and body_bullets_concat:
            total_body_chars = sum(len(x) for x in body_bullets_concat)
            cjk_count = sum(1 for ch in "".join(body_bullets_concat) if "\u4e00" <= ch <= "\u9fff")
            if (cjk_count > 30 and total_body_chars > 380) or (cjk_count <= 30 and len(" ".join(body_bullets_concat).split()) > 125):
                warnings.append({
                    "gate": "text_overflow_and_density",
                    "slide": s_idx,
                    "detail": f"High text density ({total_body_chars} chars); compress bullets further for live readability.",
                })

        for i in range(len(top_level_boxes)):
            name_a, box_a = top_level_boxes[i]
            area_a = max(1.0, box_a[2] * box_a[3])
            for j in range(i + 1, len(top_level_boxes)):
                name_b, box_b = top_level_boxes[j]
                area_b = max(1.0, box_b[2] * box_b[3])
                inter = _rect_intersection_area(box_a, box_b)
                ratio = inter / min(area_a, area_b)
                max_shape_overlap_ratio = max(max_shape_overlap_ratio, round(ratio, 4))
                if ratio > 0.08:
                    errors.append({
                        "gate": "geometry_overlap_and_aspect_ratio",
                        "slide": s_idx,
                        "detail": f"Unintended overlap ({ratio * 100:.1f}%) between '{name_a}' and '{name_b}'.",
                    })

        raw_full_notes = extract_notes_text(slide)
        notes_raw = NOTES_HEADER_RE.sub("", raw_full_notes).strip()

        # Gate 2: Claim- & Cell-Bound Numeric Verification across prose, tables, charts, diagrams & speaker notes
        if sb_idx.has_bundle and not (s_idx in slide_has_lineage_only):
            combined_slide_prose = "\n".join(prose_text_chunks + [c for c, _ in table_cells_to_audit] + [notes_raw])
            scoped_deltas = _compute_scoped_same_column_deltas(s_idx, combined_slide_prose)

            if prose_text_chunks:
                cleaned_prose = _strip_structural_labels("\n".join(prose_text_chunks))
                cleaned_prose = cleaned_prose.replace("％", "%").replace("＋", "+").replace("－", "-")
                for m in NUMERIC_FACT_RE.finditer(cleaned_prose):
                    _verify_single_numeric_claim(s_idx, m, cleaned_prose, surface="slide_prose", scoped_deltas=scoped_deltas)

            for cell_txt, u_hdr in table_cells_to_audit:
                cleaned_cell = _strip_structural_labels(cell_txt)
                for m in NUMERIC_FACT_RE.finditer(cleaned_cell):
                    _verify_single_numeric_claim(
                        s_idx,
                        m,
                        cleaned_cell,
                        surface="slide_table_cell",
                        inferred_table_header_unit=u_hdr,
                        scoped_deltas=scoped_deltas,
                    )

            if diagram_text_chunks:
                cleaned_diag = _strip_structural_labels("\n".join(diagram_text_chunks))
                for m in NUMERIC_FACT_RE.finditer(cleaned_diag):
                    # Diagram group labels without explicit slide claim links emit review warnings unless modified
                    _verify_single_numeric_claim(
                        s_idx,
                        m,
                        cleaned_diag,
                        surface="grouped_diagram",
                        is_inherited_or_diagram=is_untouched_lineage_slide,
                        scoped_deltas=scoped_deltas,
                    )

            for cv_str in chart_values_to_audit:
                for m in NUMERIC_FACT_RE.finditer(cv_str):
                    _verify_single_numeric_claim(
                        s_idx,
                        m,
                        cv_str,
                        surface="native_chart_cache",
                        is_inherited_or_diagram=is_untouched_lineage_slide,
                        scoped_deltas=scoped_deltas,
                    )

            if notes_raw:
                cleaned_notes = _strip_structural_labels(notes_raw)
                for m in NUMERIC_FACT_RE.finditer(cleaned_notes):
                    _verify_single_numeric_claim(s_idx, m, cleaned_notes, surface="speaker_notes", scoped_deltas=scoped_deltas)

        # Gate 6: Speaker Notes Presence & Non-Redundancy
        if not notes_raw:
            warnings.append({
                "gate": "assertion_evidence_and_notes_non_redundancy",
                "slide": s_idx,
                "detail": f"Slide {s_idx} has empty speaker notes.",
            })
        elif body_bullets_concat and s_idx > 1:
            b_grams = _char_ngrams(" ".join(body_bullets_concat), 3)
            n_grams = _char_ngrams(notes_raw, 3)
            if b_grams and n_grams:
                jacc = len(b_grams & n_grams) / max(1, len(b_grams | n_grams))
                norm_notes = re.sub(r"[\s•\-*]+", "", notes_raw.lower())
                verbatim_copied = sum(
                    1
                    for b_line in body_bullets_concat
                    if len(b_line) >= 16 and re.sub(r"[\s•\-*]+", "", b_line.lower()) in norm_notes
                )
                if jacc > 0.68 or verbatim_copied >= max(2, len(body_bullets_concat)):
                    warnings.append({
                        "gate": "assertion_evidence_and_notes_non_redundancy",
                        "slide": s_idx,
                        "detail": f"Speaker notes repeat slide bullets (Jaccard={jacc:.2f}, copied_bullets={verbatim_copied}); write oral commentary instead.",
                    })

    # Gate 8: Physical PDF Decode, Unique Numbered PNG Decode, Stale PNG Check, Contact Sheet & Glyph Verification
    render_verified = False
    native_office_verified = False
    hidden_count = int(deck_inspected.get("hidden_slide_count", 0))
    visible_slide_count = slide_count - hidden_count

    if render_manifest_path and render_manifest_path.is_file():
        rman = json.loads(render_manifest_path.read_text(encoding="utf-8"))
        for pw in rman.get("probe_warnings", []):
            warnings.append({"gate": "rendered_preview_verification", "detail": str(pw)})
        if rman.get("rasterizer_fallback_reason"):
            warnings.append({"gate": "rendered_preview_verification", "detail": str(rman["rasterizer_fallback_reason"])})
        if rman.get("font_substitutions_detected"):
            warnings.append({
                "gate": "rendered_preview_verification",
                "detail": f"Requested PPTX fonts substituted during PDF export: {rman['font_substitutions_detected']}.",
            })

        if rman.get("source_pptx_sha256") != pptx_sha256:
            errors.append({
                "gate": "rendered_preview_verification",
                "detail": "render_manifest.json source_pptx_sha256 does not match audited PPTX file (stale previews).",
            })

        pdf_p = Path(_clean_str(rman.get("pdf_path")))
        actual_pdf_pages = 0
        pdf_readable = False
        if not pdf_p.is_file():
            errors.append({"gate": "rendered_preview_verification", "detail": f"Rendered PDF missing: {pdf_p}"})
        else:
            try:
                try:
                    import pymupdf as fitz  # type: ignore
                except ImportError:
                    import fitz  # type: ignore
                with fitz.open(str(pdf_p)) as pdf_doc:
                    actual_pdf_pages = len(pdf_doc)
                    bad_dims = [
                        idx + 1
                        for idx in range(actual_pdf_pages)
                        if pdf_doc[idx].rect.width <= 10 or pdf_doc[idx].rect.height <= 10
                    ]
                if bad_dims:
                    errors.append({
                        "gate": "rendered_preview_verification",
                        "detail": f"Rendered PDF has degenerate page dimensions on page(s): {bad_dims}.",
                    })
                else:
                    pdf_readable = True
            except Exception as exc:
                errors.append({
                    "gate": "rendered_preview_verification",
                    "issue_type": "corrupt_rendered_pdf",
                    "detail": f"Failed to open rendered PDF '{pdf_p}': {exc}",
                })

        is_native_claim = bool(rman.get("native_office_rendered", False)) and not bool(rman.get("is_diagnostic_fallback_pdf", False))
        expected_pages = (
            visible_slide_count
            if (is_native_claim and hidden_count > 0 and actual_pdf_pages == visible_slide_count)
            else slide_count
        )
        if hidden_count > 0:
            warnings.append({
                "gate": "rendered_preview_verification",
                "detail": f"Deck contains {hidden_count} hidden slide(s): {rman.get('hidden_slide_numbers', [])}.",
            })

        if pdf_readable and actual_pdf_pages != expected_pages:
            errors.append({
                "gate": "rendered_preview_verification",
                "detail": f"Actual PDF page count ({actual_pdf_pages}) != expected rendered slide count ({expected_pages}).",
            })

        # Physically verify unique numbered PNGs, detect corrupt or duplicate paths, and reject stale extra PNGs!
        raw_png_list = [str(p) for p in (rman.get("png_paths") or [])]
        resolved_pngs = [str(Path(p).resolve()) for p in raw_png_list if str(p).strip()]
        if len(resolved_pngs) != len(set(resolved_pngs)):
            errors.append({
                "gate": "rendered_preview_verification",
                "issue_type": "duplicate_preview_png_paths",
                "detail": f"render_manifest.json contains duplicate PNG paths ({len(resolved_pngs)} listed, {len(set(resolved_pngs))} unique).",
            })

        corrupt_or_missing_pngs: list[str] = []
        previews_dir_detected: Path | None = None
        for idx_p, p_str in enumerate(raw_png_list, start=1):
            pp = Path(p_str)
            if previews_dir_detected is None:
                previews_dir_detected = pp.parent
            expected_name = f"slide_{idx_p:02d}.png"
            if pp.name != expected_name:
                warnings.append({
                    "gate": "rendered_preview_verification",
                    "detail": f"Preview PNG #{idx_p} named '{pp.name}' instead of canonical '{expected_name}'.",
                })
            if not pp.is_file():
                corrupt_or_missing_pngs.append(f"#{idx_p}:missing({pp.name})")
                continue
            try:
                with Image.open(pp) as pim:
                    pim.load()
                    if pim.width < 32 or pim.height < 32:
                        corrupt_or_missing_pngs.append(f"#{idx_p}:tiny({pim.size})")
            except Exception as exc:
                corrupt_or_missing_pngs.append(f"#{idx_p}:corrupt({pp.name}:{exc})")

        if len(raw_png_list) != expected_pages or corrupt_or_missing_pngs:
            errors.append({
                "gate": "rendered_preview_verification",
                "issue_type": "missing_or_corrupt_preview_png",
                "detail": f"Expected {expected_pages} valid PNG previews; got {len(raw_png_list)}, failures={corrupt_or_missing_pngs}.",
            })

        # Check for stale extra `slide_*.png` files on disk in `previews_dir`
        if previews_dir_detected and previews_dir_detected.is_dir():
            disk_slide_pngs = sorted(str(p.resolve()) for p in previews_dir_detected.glob("slide_*.png"))
            extra_stale = sorted(set(disk_slide_pngs) - set(resolved_pngs))
            if extra_stale:
                errors.append({
                    "gate": "rendered_preview_verification",
                    "issue_type": "stale_extra_preview_pngs",
                    "detail": f"Stale extra preview PNG(s) found in previews directory: {[Path(x).name for x in extra_stale]}.",
                })

        # Verify `contact_sheet.png` exists and decodes cleanly
        cs_str = _clean_str(rman.get("contact_sheet_png"))
        cs_ok = False
        if not cs_str or not Path(cs_str).is_file():
            errors.append({
                "gate": "rendered_preview_verification",
                "issue_type": "missing_contact_sheet",
                "detail": f"Contact sheet PNG missing: {cs_str!r}.",
            })
        else:
            try:
                with Image.open(cs_str) as csim:
                    csim.load()
                    cs_ok = csim.width >= 64 and csim.height >= 64
            except Exception as exc:
                errors.append({
                    "gate": "rendered_preview_verification",
                    "issue_type": "corrupt_contact_sheet",
                    "detail": f"Corrupt contact_sheet.png: {exc}",
                })

        v_checks = rman.get("visual_checks", [])
        blank_pages = [vc["slide_number"] for vc in v_checks if not vc.get("is_visually_non_blank", False)]
        tofu_pages = [vc["slide_number"] for vc in v_checks if vc.get("has_missing_glyph_tofu", False)]
        missing_title_pages = [vc["slide_number"] for vc in v_checks if vc.get("title_rendered_in_pdf") is False]

        if blank_pages:
            errors.append({
                "gate": "rendered_preview_verification",
                "detail": f"Rendered PNG previews lack visible content inside shape regions on slides: {blank_pages}.",
            })
        if tofu_pages:
            errors.append({
                "gate": "rendered_preview_verification",
                "issue_type": "missing_glyph_tofu",
                "detail": f"Rendered PDF contains missing-glyph replacement characters on slides: {tofu_pages}.",
            })
        if missing_title_pages:
            warnings.append({
                "gate": "rendered_preview_verification",
                "detail": f"Expected slide title text not extracted from rendered PDF spans on slides: {missing_title_pages}; inspect full-size PNGs.",
            })
        for vc in v_checks:
            if vc.get("edge_clipping_warning"):
                warnings.append({
                    "gate": "rendered_preview_verification",
                    "slide": vc["slide_number"],
                    "detail": "High foreground contrast on outer 3px rim; inspect PNG preview for potential border clipping.",
                })

        if (
            pdf_readable
            and actual_pdf_pages == expected_pages
            and len(raw_png_list) == expected_pages
            and len(resolved_pngs) == len(set(resolved_pngs))
            and not corrupt_or_missing_pngs
            and cs_ok
            and not blank_pages
            and not tofu_pages
            and rman.get("source_pptx_sha256") == pptx_sha256
        ):
            render_verified = True
            native_office_verified = is_native_claim

    num_acc: float | None = round(verified_numeric_claims / checked_numeric_claims, 4) if checked_numeric_claims > 0 else None

    return {
        "passed": len(errors) == 0,
        "pptx_path": str(pptx_path.resolve()),
        "pptx_sha256": pptx_sha256,
        "slide_count": slide_count,
        "hidden_slide_count": hidden_count,
        "native_office_render_verified": native_office_verified,
        "render_preview_verified": render_verified,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "metrics": {
            "checked_numeric_claims": checked_numeric_claims,
            "verified_numeric_claims": verified_numeric_claims,
            "numeric_accuracy_ratio": num_acc,
            "evidence_coverage_ratio": evidence_coverage,
            "primary_scientific_coverage_ratio": primary_scientific_coverage,
            "master_fingerprint_preserved": master_fingerprint_preserved,
            "min_observed_body_font_pt": min_observed_body_font_pt,
            "max_shape_overlap_ratio": max_shape_overlap_ratio,
            "render_preview_verified": render_verified,
            "native_office_render_verified": native_office_verified,
        },
        "errors": errors,
        "warnings": warnings,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Claim- & Cell-Bound Academic PPT Science & Render Auditor v4.0")
    ap.add_argument("--pptx", type=Path, required=True)
    ap.add_argument("--source-bundle", type=Path, default=None)
    ap.add_argument("--evidence-map", type=Path, default=None)
    ap.add_argument("--claim-ledger", type=Path, default=None)
    ap.add_argument("--render-manifest", type=Path, default=None)
    ap.add_argument("--expected-template", type=Path, default=None)
    ap.add_argument("--target-slides", type=int, default=None)
    ap.add_argument("--output", type=Path, default=None)
    args = ap.parse_args()

    rep = audit_deck(
        pptx_path=args.pptx,
        source_bundle_path=args.source_bundle,
        evidence_map_path=args.evidence_map,
        render_manifest_path=args.render_manifest,
        target_slide_count=args.target_slides,
        expected_template_pptx=args.expected_template,
        claim_ledger_path=args.claim_ledger,
    )
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(rep, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if rep["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
