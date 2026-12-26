#!/usr/bin/env python3
"""Unified CLI entry point for sci-pdf-evidence-parser.

Commands:
  1. Harbor end-to-end execution (early checkpoint + full parse + evidence index):
     python3 pdf_toolkit.py run --case /input/case.json --work /app/work --output /app/output

  2. Standalone single-PDF full structural parse:
     python3 pdf_toolkit.py parse --pdf paper.pdf --out ./parsed_out

  3. Fast PDF preflight & environment probe:
     python3 pdf_toolkit.py preflight --pdf paper.pdf

  4. Toolkit self-check:
     python3 pdf_toolkit.py self-check
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import contract_guard  # noqa: E402
import layout_engine  # noqa: E402
import preflight  # noqa: E402
import structures_ocr  # noqa: E402


def parse_single_pdf(
    pdf_path: Path,
    work_dir: Path,
    caps: dict[str, Any] | None = None,
    doc_prefix: str = "d1",
) -> dict[str, Any]:
    """Run full deterministic extraction on one PDF with collision-free IDs (`d1_...`)."""
    t0 = time.perf_counter()
    work_dir.mkdir(parents=True, exist_ok=True)
    if caps is None:
        caps = preflight.probe_environment()

    prof = preflight.inspect_pdf(pdf_path, caps)
    if prof.get("locked") or not prof.get("exists") or prof.get("status") != "ok":
        issue = "encrypted_locked_pdf" if prof.get("locked") else prof.get("status", "unreadable_pdf")
        unc = [{
            "issue_type": issue,
            "doc_id": prof.get("doc_id", pdf_path.stem),
            "doc_prefix": doc_prefix,
            "path": str(pdf_path),
            "status": "rejected_encrypted" if prof.get("locked") else "unverifiable",
            "detail": "; ".join(prof.get("errors", [])) or f"Cannot read PDF ({issue}).",
        }]
        return {
            "doc_id": prof.get("doc_id", pdf_path.stem),
            "doc_prefix": doc_prefix,
            "status": "rejected_encrypted" if prof.get("locked") else "unverifiable",
            "preflight": prof,
            "layout": {"blocks": [], "headers_footers": [], "footnotes": [], "section_tree": [], "continuations": [], "reading_order_markdown": ""},
            "tables": [],
            "stitched_tables": [],
            "equations": [],
            "ocr_regions": [],
            "evidence_records": [],
            "uncertainty": unc,
            "review_queue": unc,
            "full_markdown": f"# Unreadable Document: `{pdf_path.name}`\n\n- Status: `{issue}`\n",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    # Use the actual opener for this document. One broken input or optional
    # extension must not poison the backend selection for a subsequent document.
    backend = prof.get("backend")
    caps = {**caps, "python_modules":dict(caps.get("python_modules", {})),
            "cli_tools":dict(caps.get("cli_tools", {}))}
    if backend in ("pypdf", "poppler_cli"):
        caps["python_modules"]["pdfplumber"] = False
    if backend == "poppler_cli" and prof.get("poppler_tool") == "pdftotext":
        caps["cli_tools"]["pdftohtml"] = None
    issues, stages = [], {}

    def stage(name, fn, fallback, *args, **kwargs):
        try:
            result = fn(*args, **kwargs)
            stages[name] = {"status":"ran"}
            return result
        except Exception as exc:
            # Return other independently extracted evidence, without hiding a partial parse.
            desc = type(exc).__name__
            stages[name] = {"status":"failed", "exception":desc}
            issues.append({"issue_type":"extraction_stage_failed", "stage":name, "status":"partial",
                "doc_id":prof["doc_id"], "backend":backend, "exception":desc,
                "detail":f"{name} failed ({desc}). Verify this part against the original PDF."})
            return fallback

    tables, stitched_tables, table_bboxes_by_page = stage(
        "tables", structures_ocr.extract_tables_from_pdf, ([], [], {}),
        pdf_path, prof, work_dir, caps=caps, doc_prefix=doc_prefix)
    equations, eq_bboxes_by_page = stage(
        "equations", structures_ocr.extract_equations_from_pdf, ([], {}),
        pdf_path, prof, table_bboxes_by_page, work_dir, caps=caps, doc_prefix=doc_prefix)
    blank_layout = {"blocks":[], "headers_footers":[], "footnotes":[], "section_tree":[],
                    "continuations":[], "reading_order_markdown":"", "page_status":[]}
    layout_res = stage("layout", layout_engine.extract_document_layout, blank_layout,
        pdf_path, prof, table_bboxes_by_page=table_bboxes_by_page,
        equation_bboxes_by_page=eq_bboxes_by_page, caps=caps, doc_prefix=doc_prefix)
    ocr_regions, uncertainties = stage(
        "visual_ocr", structures_ocr.process_visual_and_ocr_regions, ([], []),
        pdf_path, prof, layout_res["blocks"], work_dir, caps=caps, doc_prefix=doc_prefix)
    uncertainties.extend(issues)
    if backend != "pymupdf":
        if stages["equations"]["status"]=="ran":
            stages["equations"]={"status":"text_only","reason":"Baseline geometry unavailable"}
        if backend != "pdfplumber" and stages["tables"]["status"]=="ran":
            stages["tables"]={"status":"text_only","reason":"No grid backend available"}
        for blk in layout_res["blocks"]:
            import re
            if re.search(r"(?:[=≈∑≤≥∫±×]|[↔→])", blk["text"]):
                uncertainties.append({"issue_type":"verify_math_geometry","doc_id":prof["doc_id"],
                    "page":blk["page"],"evidence_id":blk["block_id"],"status":"partial",
                    "detail":"Math-like text retained. Check superscripts, subscripts and signs on the original page."})
    for row in layout_res.get("page_status", []):
        if row["status"] in {"unavailable","text_only","empty"}:
            uncertainties.append({"issue_type":"page_"+row["status"],"page":row["page"],
                "backend":row["backend"],"status":"partial","doc_id":prof["doc_id"],
                "detail":"Check available text, visual content and physical coordinates against this page."})
    for table in tables:
        for warning in table.get("warnings", []):
            uncertainties.append({"issue_type":"table_review","status":"partial",
                "doc_id":prof["doc_id"],"page":table["page"],"evidence_id":table["table_id"],"detail":warning})

    for row in tables + equations:
        if not row.get("crop_path"):
            uncertainties.append({"issue_type":"preview_unavailable", "status":"partial",
                "doc_id":prof["doc_id"], "page":row["page"],
                "evidence_id":row.get("table_id",row.get("equation_id")),
                "detail":"No crop was rendered. Use the original page and bounding box."})
    for blk in layout_res["blocks"] + layout_res["headers_footers"]:
        if blk.get("has_geometry") is False:
            blk["bbox"] = None
            blk["column"] = None
            for line in blk.get("lines", []):
                if isinstance(line, dict):
                    line["bbox"] = None
    # Guard against silent empty extraction on a non-empty digital PDF
    total_digital_chars = sum(int(p.get("char_count", 0)) for p in prof.get("pages", []))
    if total_digital_chars >= 25 and not layout_res["blocks"] and not tables and not equations:
        uncertainties.append({
            "issue_type": "empty_extraction_on_nonblank_pdf",
            "doc_id": prof["doc_id"],
            "status": "unverifiable",
            "detail": f"Preflight reported {total_digital_chars} chars, but layout extractor produced 0 blocks.",
        })

    # 5. Assemble complete evidence index (including body blocks, footnotes, headers/footers, tables, equations, OCR)
    evidence_records: list[dict[str, Any]] = []
    for blk in layout_res["blocks"] + layout_res["headers_footers"]:
        evidence_records.append({
            "evidence_id": blk["block_id"],
            "doc_id": prof["doc_id"],
            "kind": blk["block_type"],
            "page": blk["page"],
            "pdf_page_index": blk["pdf_page_index"],
            "printed_page_label": blk["printed_page_label"],
            "column": blk["column"],
            "bbox": blk["bbox"],
            "excerpt": blk["text"],
            "continues_to": blk.get("continues_to"),
            "continued_from": blk.get("continued_from"),
            "extractor": blk["extractor"],
            "geometry": "page_only" if blk.get("has_geometry") is False else ("positioned" if blk.get("bbox") else "unavailable"),
            "confidence": blk["confidence"],
            "warnings": blk.get("warnings", []),
        })

    for tbl in tables:
        evidence_records.append({
            "evidence_id": tbl["table_id"],
            "doc_id": prof["doc_id"],
            "kind": "table",
            "page": tbl["page"],
            "pdf_page_index": tbl["pdf_page_index"],
            "printed_page_label": tbl["printed_page_label"],
            "column": 0,
            "bbox": tbl["bbox"],
            "caption": tbl.get("caption"),
            "n_rows": tbl["n_rows"],
            "n_cols": tbl["n_cols"],
            "has_merged_cells": tbl["has_merged_cells"],
            "excerpt": tbl["markdown"][:800],
            "crop_path": tbl["crop_path"],
            "extractor": tbl["extractor"],
            "warnings": tbl.get("warnings", []),
            "confidence": tbl["confidence"],
        })

    for st in stitched_tables:
        evidence_records.append({
            "evidence_id": st["stitched_table_id"],
            "doc_id": prof["doc_id"],
            "kind": "stitched_cross_page_table",
            "pages": st["pages"],
            "member_table_ids": st["member_table_ids"],
            "caption": st.get("caption"),
            "total_data_rows": st["total_data_rows"],
            "excerpt": st["markdown"][:900],
            "extractor": f"{backend}:cross_page_table_stitcher",
            "confidence": 0.95,
        })

    for eq in equations:
        evidence_records.append({
            "evidence_id": eq["equation_id"],
            "doc_id": prof["doc_id"],
            "kind": "equation",
            "eq_number": eq.get("eq_number"),
            "page": eq["page"],
            "pdf_page_index": eq["pdf_page_index"],
            "printed_page_label": eq["printed_page_label"],
            "column": 0,
            "bbox": eq["bbox"],
            "excerpt": eq["normalized_text"],
            "raw_text": eq["raw_text"],
            "crop_path": eq["crop_path"],
            "extractor": eq["extractor"],
            "confidence": eq["confidence"],
        })

    for orec in ocr_regions:
        evidence_records.append({
            "evidence_id": orec["region_id"],
            "doc_id": prof["doc_id"],
            "kind": orec["region_type"],
            "page": orec["page"],
            "pdf_page_index": orec["pdf_page_index"],
            "printed_page_label": orec["printed_page_label"],
            "column": 0,
            "bbox": orec["bbox"],
            "excerpt": orec["text"][:600] if orec["text"] else f"[{orec['ocr_status']}]",
            "crop_path": orec["crop_path"],
            "extractor": f"ocr:{orec['ocr_engine']}",
            "confidence": orec["confidence"],
        })

    # Compose comprehensive Markdown artifact (including OCR text & crop references)
    md_parts = [
        f"# Parsed Scientific Document: `{pdf_path.name}` (`{prof['doc_id']}`, prefix=`{doc_prefix}`)\n",
        f"- Pages: {prof['page_count']} | Backend: `{prof.get('backend')}` | Classifications: `{json.dumps(prof['classification_counts'], ensure_ascii=False)}`\n",
        "## 1. Main Reading-Order Stream\n",
        layout_res["reading_order_markdown"],
    ]
    if tables:
        md_parts.append("\n## 2. Reconstructed Tables\n")
        for tbl in tables:
            md_parts.append(f"### `{tbl['table_id']}` (p.{tbl['page']}, label={tbl['printed_page_label']}, merged={tbl['has_merged_cells']}, crop=`{tbl['crop_path']}`)\n")
            if tbl.get("caption"):
                md_parts.append(f"**Caption**: {tbl['caption']}\n")
            md_parts.append(tbl["markdown"] + "\n")
    if stitched_tables:
        md_parts.append("\n## 3. Cross-Page Stitched Tables\n")
        for st in stitched_tables:
            md_parts.append(f"### `{st['stitched_table_id']}` (pages {st['pages']}, rows={st['total_data_rows']})\n")
            md_parts.append(st["markdown"] + "\n")
    if equations:
        md_parts.append("\n## 4. Extracted Equations\n")
        for eq in equations:
            num_tag = f" {eq['eq_number']}" if eq.get("eq_number") else ""
            md_parts.append(f"- `{eq['equation_id']}` (p.{eq['page']}, bbox={eq['bbox']}, crop=`{eq['crop_path']}`): `{eq['normalized_text']}`{num_tag}\n")
    if ocr_regions:
        md_parts.append("\n## 5. Scanned & Embedded Raster OCR Regions\n")
        for orec in ocr_regions:
            md_parts.append(
                f"### `{orec['region_id']}` ({orec['region_type']}, p.{orec['page']}, engine=`{orec['ocr_engine']}`, "
                f"status=`{orec['ocr_status']}`, conf={orec['confidence']}, crop=`{orec['crop_path']}`)\n"
            )
            if orec["text"]:
                md_parts.append(orec["text"] + "\n")
    if uncertainties:
        md_parts.append("\n## 6. Uncertainty & Unreadable Region Audit\n")
        for u in uncertainties:
            md_parts.append(f"- **[{u['issue_type']}]** p.{u.get('page')} bbox={u.get('bbox')}: {u['detail']} (crop: `{u.get('crop_path')}`)\n")

    if not evidence_records and not uncertainties:
        uncertainties.append({"issue_type":"no_evidence", "status":"unverifiable",
            "doc_id":prof["doc_id"], "detail":"No usable evidence was extracted."})
    overall_status = "partial" if uncertainties or not evidence_records else "success"
    return {
        "doc_id": prof["doc_id"],
        "doc_prefix": doc_prefix,
        "status": overall_status,
        "preflight": prof,
        "layout": layout_res,
        "stage_status": stages,
        "tables": tables,
        "stitched_tables": stitched_tables,
        "equations": equations,
        "ocr_regions": ocr_regions,
        "evidence_records": evidence_records,
        "uncertainty": uncertainties,
        "review_queue": uncertainties,
        "full_markdown": "\n".join(md_parts),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def write_work_artifacts(work_dir: Path, bundles: list[dict[str, Any]]) -> dict[str, str]:
    """Persist structured_parse.json, parsed_document.md, evidence.jsonl, and review_queue.json."""
    work_dir.mkdir(parents=True, exist_ok=True)
    preflight_path = work_dir / "preflight.json"
    structured_path = work_dir / "structured_parse.json"
    md_path = work_dir / "parsed_document.md"
    ev_path = work_dir / "evidence.jsonl"
    rq_path = work_dir / "review_queue.json"

    preflight_path.write_text(
        json.dumps([b["preflight"] for b in bundles], ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    structured_path.write_text(
        json.dumps(bundles, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    md_path.write_text(
        "\n\n---\n\n".join(b.get("full_markdown", "") for b in bundles) + "\n",
        encoding="utf-8",
    )

    ev_lines: list[str] = []
    all_rq: list[dict[str, Any]] = []
    for b in bundles:
        for rec in b.get("evidence_records", []):
            ev_lines.append(json.dumps(rec, ensure_ascii=False))
        all_rq.extend(b.get("review_queue", []))

    ev_path.write_text("\n".join(ev_lines) + ("\n" if ev_lines else ""), encoding="utf-8")
    rq_path.write_text(json.dumps(all_rq, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return {
        "preflight_json": str(preflight_path),
        "structured_parse_json": str(structured_path),
        "parsed_document_md": str(md_path),
        "evidence_jsonl": str(ev_path),
        "review_queue_json": str(rq_path),
    }


def _autofill_structural_contract_fields(checkpoint: dict[str, Any], spec: dict[str, Any], bundles: list[dict[str, Any]]) -> None:
    """Populate common structural contract keys when explicitly declared and still empty."""
    combined_md = "\n\n---\n\n".join(b.get("full_markdown", "") for b in bundles)
    all_sections = [s for b in bundles for s in b["layout"].get("section_tree", [])]
    all_tables = [t for b in bundles for t in b.get("tables", [])]
    all_equations = [e for b in bundles for e in b.get("equations", [])]
    all_blocks = [blk for b in bundles for blk in b["layout"].get("blocks", [])]

    for key in list(checkpoint.keys()):
        val = checkpoint.get(key)
        k_low = key.lower()
        if val in ("", None) and k_low in {"markdown", "parsed_markdown", "full_text", "parsed_text", "document_markdown"}:
            checkpoint[key] = combined_md
        elif val == [] and k_low in {"sections", "section_tree", "outline", "headings"}:
            checkpoint[key] = all_sections
        elif val == [] and k_low in {"tables", "extracted_tables"}:
            checkpoint[key] = all_tables
        elif val == [] and k_low in {"equations", "formulas"}:
            checkpoint[key] = all_equations
        elif val == [] and k_low in {"blocks", "paragraphs"}:
            checkpoint[key] = all_blocks


def _copy_distinct(src, dst):
    if Path(src).resolve() != Path(dst).resolve():
        shutil.copy2(src, dst)


def cmd_run(args: argparse.Namespace) -> int:
    t_start = time.perf_counter()
    deadline = t_start + max(15, int(args.deadline_seconds))
    work_dir = Path(args.work)
    out_dir = Path(args.output)
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    result_path = out_dir / "result.json"

    # Stage 0: Immediate schema-safe partial checkpoint BEFORE heavy imports/parsing
    spec = contract_guard.inspect_case_contract(args.case)
    checkpoint = contract_guard.init_checkpoint(spec, result_path)
    first_checkpoint_ms = round((time.perf_counter() - t_start) * 1000.0, 2)

    caps = preflight.probe_environment()
    pdfs, missing_pdfs = contract_guard.discover_case_pdfs(
        spec["case_data"],
        case_path=args.case,
        explicit_pdfs=args.pdf if args.pdf else None,
    )

    if missing_pdfs and isinstance(checkpoint.get("uncertainty"), list):
        for mp in missing_pdfs:
            contract_guard.append_generated(checkpoint, spec, "uncertainty", {
                "issue_type": "missing_declared_input_pdf",
                "path": mp,
                "status": "unverifiable",
                "detail": f"Declared PDF path '{mp}' could not be found.",
            })

    if not pdfs:
        if contract_guard.can_write_top_key("status", spec):
            checkpoint["status"] = contract_guard.choose_allowed_status("unverifiable", spec.get("status_enum"))
        if isinstance(checkpoint.get("uncertainty"), list):
            contract_guard.append_generated(checkpoint, spec, "uncertainty", {
                "issue_type": "missing_input_pdf",
                "status": "unverifiable",
                "detail": "No readable input PDF path found in case.json or /input directory.",
            })
        if isinstance(checkpoint.get("change_records"), list):
            contract_guard.append_generated(checkpoint, spec, "change_records", {
                "timestamp": contract_guard.utc_now_iso(),
                "stage": "pdf_discovery",
                "detail": "Halted cleanly because 0 PDFs were found.",
            })
        contract_guard.atomic_write_json(result_path, checkpoint)
        print(json.dumps({
            "status": "no_pdf_found",
            "case_id": spec["case_id"],
            "first_checkpoint_ms": first_checkpoint_ms,
            "result_json": str(result_path),
        }, ensure_ascii=False, indent=2))
        return 0

    bundles: list[dict[str, Any]] = []
    for doc_idx, pdf_file in enumerate(pdfs, start=1):
        doc_prefix = f"d{doc_idx}"
        if time.perf_counter() > deadline:
            bundles.append({
                "doc_id": pdf_file.stem,
                "doc_prefix": doc_prefix,
                "status": "partial",
                "preflight": {"doc_id": pdf_file.stem, "path": str(pdf_file), "page_count": 0, "classification_counts": {}},
                "layout": {"blocks": [], "headers_footers": [], "footnotes": [], "section_tree": [], "continuations": [], "reading_order_markdown": ""},
                "tables": [],
                "stitched_tables": [],
                "equations": [],
                "ocr_regions": [],
                "evidence_records": [],
                "uncertainty": [{
                    "issue_type": "deadline_exceeded",
                    "doc_id": pdf_file.stem,
                    "status": "partial",
                    "detail": f"Skipped remaining PDF {pdf_file.name} to preserve deadline ({args.deadline_seconds}s).",
                }],
                "review_queue": [],
                "full_markdown": f"# Skipped Due to Deadline: `{pdf_file.name}`\n",
                "elapsed_ms": 0.0,
            })
            continue

        try:
            b = parse_single_pdf(pdf_file, work_dir, caps=caps, doc_prefix=doc_prefix)
        except Exception as exc:
            b = {
                "doc_id": pdf_file.stem,
                "doc_prefix": doc_prefix,
                "status": "unverifiable",
                "preflight": {"doc_id": pdf_file.stem, "path": str(pdf_file), "page_count": 0, "classification_counts": {}},
                "layout": {"blocks": [], "headers_footers": [], "footnotes": [], "section_tree": [], "continuations": [], "reading_order_markdown": ""},
                "tables": [],
                "stitched_tables": [],
                "equations": [],
                "ocr_regions": [],
                "evidence_records": [],
                "uncertainty": [{
                    "issue_type": "unexpected_parser_exception",
                    "doc_id": pdf_file.stem,
                    "status": "unverifiable",
                    "detail": f"Exception while parsing {pdf_file.name}: {exc}",
                }],
                "review_queue": [],
                "full_markdown": f"# Parser Error: `{pdf_file.name}`\n\n- Error: `{exc}`\n",
                "elapsed_ms": 0.0,
            }
        bundles.append(b)

        # Persist completed document artifacts incrementally after each PDF
        artifact_paths = write_work_artifacts(work_dir, bundles)
        _copy_distinct(artifact_paths["parsed_document_md"], out_dir / "parsed_document.md")

    artifact_paths = write_work_artifacts(work_dir, bundles)
    _copy_distinct(artifact_paths["parsed_document_md"], out_dir / "parsed_document.md")
    _copy_distinct(artifact_paths["evidence_jsonl"], out_dir / "evidence.jsonl")

    all_ev = [rec for b in bundles for rec in b.get("evidence_records", [])]
    all_unc = [u for b in bundles for u in b.get("uncertainty", [])]
    any_locked = any(b["status"] == "rejected_encrypted" for b in bundles)

    import reconcile
    index = reconcile.index(bundles)
    contract_guard.atomic_write_json(out_dir / "document_index.json", index)
    _copy_distinct(artifact_paths["structured_parse_json"], out_dir / "structured_parse.json")
    for problem in index["issues"]:
        all_unc.append({"issue_type": "reconciliation", "status": "partial", "detail": str(problem)})
    # Promote only images referenced by this run. Old crops may remain in a reused work directory.
    if work_dir.resolve() != out_dir.resolve():
        targets = {"documents":bundles}
        _, missing = contract_guard.promote_referenced_previews(targets, work_dir, out_dir)
        if missing:
            all_unc.append({"issue_type":"missing_preview_files","status":"partial",
                            "detail":f"Verify {len(missing)} missing previews against source pages."})
        delivered = targets["documents"]
        for b in delivered:
            for rec in b["evidence_records"] + b["uncertainty"]:
                crop = rec.get("crop_path")
                if crop and crop.startswith("previews/"):
                    b["full_markdown"]=b["full_markdown"].replace("crops/"+Path(crop).name,crop)
        contract_guard.atomic_write_json(out_dir/"structured_parse.json", delivered)
        index = reconcile.index(delivered)
        contract_guard.atomic_write_json(out_dir/"document_index.json", index)
        (out_dir/"parsed_document.md").write_text("\n\n---\n\n".join(b["full_markdown"] for b in delivered)+"\n",encoding="utf8")
        lines = (json.dumps(e, ensure_ascii=False)+"\n" for b in delivered for e in b["evidence_records"])
        (out_dir/"evidence.jsonl").write_text("".join(lines),encoding="utf8")
        bundles = delivered
        all_ev = [rec for b in bundles for rec in b["evidence_records"]]
    _autofill_structural_contract_fields(checkpoint, spec, bundles)
    for key in list(checkpoint):
        name = key.lower()
        if checkpoint[key] == [] and name in ("references", "footnotes", "figures", "table_captions", "running_bands", "stitched_tables", "table_maps", "abstract"):
            checkpoint[key] = [row for doc in index["documents"] for row in doc[name]]
        if len(index["documents"]) == 1 and name in ("title", "abstract") and checkpoint[key] in (None, ""):
            checkpoint[key] = " ".join(x["text"] for x in index["documents"][0][name])

    if contract_guard.can_write_top_key("sources", spec) and isinstance(checkpoint.get("sources"), list):
        checkpoint["sources"] = all_ev
    if contract_guard.can_write_top_key("uncertainty", spec) and isinstance(checkpoint.get("uncertainty"), list):
        checkpoint["uncertainty"] = checkpoint["uncertainty"] + all_unc

    # Write summary into `result` ONLY when allowed by schema and without overwriting declared sub-properties
    if (
        contract_guard.can_write_top_key("result", spec)
        and not spec.get("result_has_declared_subprops")
        and (checkpoint.get("result") in (None, {}))
    ):
        checkpoint["result"] = {
            "documents_parsed": len(bundles),
            "document_index": "document_index.json",
            "structured_parse": "structured_parse.json",
            "parsed_markdown_artifact": "parsed_document.md",
            "evidence_jsonl_artifact": "evidence.jsonl",
            "document_summaries": [
                {
                    "doc_id": b["doc_id"],
                    "doc_prefix": b["doc_prefix"],
                    "status": b["status"],
                    "page_count": b["preflight"].get("page_count", 0),
                    "section_outline": b["layout"].get("section_tree", []),
                    "block_count": len(b["layout"].get("blocks", [])),
                    "table_count": len(b["tables"]),
                    "stitched_table_count": len(b["stitched_tables"]),
                    "equation_count": len(b["equations"]),
                    "ocr_region_count": len(b["ocr_regions"]),
                    "uncertainty_count": len(b["uncertainty"]),
                }
                for b in bundles
            ],
        }

    # Only project this automatically generated draft. The full structures stay
    # in structured_parse.json and strict finalization still checks user edits.
    if spec["contract_kind"] == "json_schema":
        for key in checkpoint:
            if key != "case_id":
                checkpoint[key] = contract_guard.generated_field(spec, key, checkpoint[key])
    unresolved_req = contract_guard.find_unresolved_required_fields(checkpoint, spec)
    if bundles and all(b["status"]=="unverifiable" for b in bundles):
        desired_status="unverifiable"
    elif any_locked and len(bundles) == 1:
        desired_status = "rejected_encrypted"
    elif all_unc or missing_pdfs or unresolved_req or not all_ev or spec.get("case_parse_error") or spec["contract_kind"] in ("prose","unspecified"):
        desired_status = "partial"
    else:
        desired_status = "success"

    if contract_guard.can_write_top_key("status", spec):
        checkpoint["status"] = contract_guard.choose_allowed_status(desired_status, spec.get("status_enum"))

    promoted, _ = contract_guard.promote_referenced_previews(checkpoint, work_dir, out_dir)
    if isinstance(checkpoint.get("change_records"), list):
        contract_guard.append_generated(checkpoint, spec, "change_records", {
            "timestamp": contract_guard.utc_now_iso(),
            "stage": "deterministic_parse_complete",
            "detail": (
                f"Parsed {len(bundles)} PDF(s); evidence={len(all_ev)}, uncertainty={len(all_unc)}, "
                f"unresolved_required_fields={unresolved_req}, promoted_previews={len(promoted)}."
            ),
        })
    validation_errors = contract_guard.validate_result_payload(checkpoint, spec)
    if validation_errors and desired_status == "success":
        desired_status = "partial"
        if contract_guard.can_write_top_key("status", spec):
            checkpoint["status"] = contract_guard.choose_allowed_status(desired_status, spec.get("status_enum"))
    contract_guard.atomic_write_json(result_path, checkpoint)

    total_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
    summary = {
        "status": checkpoint.get("status", desired_status),
        "case_id": spec["case_id"],
        "contract_kind": spec["contract_kind"],
        "allows_extra_top_keys": spec["allows_extra_top_keys"],
        "required_contract_keys": spec["required_keys"],
        "unresolved_required_fields": unresolved_req,
        "validation_errors": validation_errors,
        "first_checkpoint_ms": first_checkpoint_ms,
        "total_elapsed_ms": total_ms,
        "pdfs_parsed": [str(p) for p,b in zip(pdfs,bundles) if b["preflight"].get("status")=="ok"],
        "document_status": [{"id":b["doc_prefix"],"status":b["status"],"backend":b["preflight"].get("backend")}
                            for b in bundles],
        "missing_declared_pdfs": missing_pdfs,
        "counts": {
            "evidence_records": len(all_ev),
            "tables": sum(len(b["tables"]) for b in bundles),
            "stitched_tables": sum(len(b["stitched_tables"]) for b in bundles),
            "equations": sum(len(b["equations"]) for b in bundles),
            "continuations": sum(len(b["layout"].get("continuations", [])) for b in bundles),
            "review_queue_items": len(all_unc),
        },
        "work_artifacts": artifact_paths,
        "result_json": str(result_path),
        "next_step_hint": (
            "Inspect parsed_document.md and review_queue.json (plus crops/*.png for scanned/ambiguous items), "
            "populate all unresolved_required_fields in agent_patch.json with evidence_ids, "
            "and run contract_guard.py finalize --strict."
        ),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def cmd_parse(args: argparse.Namespace) -> int:
    caps = preflight.probe_environment()
    out_dir = Path(args.out)
    bundle = parse_single_pdf(Path(args.pdf), out_dir, caps=caps, doc_prefix="d1")
    paths = write_work_artifacts(out_dir, [bundle])
    print(json.dumps({
        "doc_id": bundle["doc_id"],
        "status": bundle["status"],
        "elapsed_ms": bundle["elapsed_ms"],
        "counts": {
            "blocks": len(bundle["layout"]["blocks"]),
            "headers_footers": len(bundle["layout"]["headers_footers"]),
            "footnotes": len(bundle["layout"]["footnotes"]),
            "continuations": len(bundle["layout"]["continuations"]),
            "tables": len(bundle["tables"]),
            "stitched_tables": len(bundle["stitched_tables"]),
            "equations": len(bundle["equations"]),
            "ocr_regions": len(bundle["ocr_regions"]),
            "uncertainty": len(bundle["uncertainty"]),
        },
        "artifacts": paths,
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_preflight(args: argparse.Namespace) -> int:
    caps = preflight.probe_environment()
    prof = preflight.inspect_pdf(Path(args.pdf), caps=caps)
    print(json.dumps({"capabilities": caps, "preflight": prof}, ensure_ascii=False, indent=2))
    return 0


def cmd_self_check(_args: argparse.Namespace) -> int:
    caps = preflight.probe_environment()
    print(json.dumps({
        "skill": "sci-pdf-evidence-parser",
        "status": "ready" if caps["preferred_text_backend"] != "none" else "degraded_no_pdf_backend",
        "capabilities": caps,
    }, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="sci-pdf-evidence-parser unified CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="Harbor case.json -> early checkpoint -> full parse -> evidence index")
    p_run.add_argument("--case", type=Path, required=False, default=Path("/input/case.json"))
    p_run.add_argument("--pdf", action="append", default=[], help="Optional explicit PDF override path(s)")
    p_run.add_argument("--work", type=Path, default=Path("/app/work"))
    p_run.add_argument("--output", type=Path, default=Path("/app/output"))
    p_run.add_argument("--first-save-seconds", type=int, default=30)
    p_run.add_argument("--deadline-seconds", type=int, default=600)

    p_parse = sub.add_parser("parse", help="Standalone single-PDF structural extraction")
    p_parse.add_argument("--pdf", type=Path, required=True)
    p_parse.add_argument("--out", type=Path, required=True)

    p_pre = sub.add_parser("preflight", help="Inspect PDF structure, encryption, scan/garble status, and page labels")
    p_pre.add_argument("--pdf", type=Path, required=True)

    sub.add_parser("self-check", help="Check runtime PDF and OCR backend availability")
    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.cmd == "run":
        return cmd_run(args)
    if args.cmd == "parse":
        return cmd_parse(args)
    if args.cmd == "preflight":
        return cmd_preflight(args)
    if args.cmd == "self-check":
        return cmd_self_check(args)
    return 1


if __name__ == "__main__":
    contract_guard.ensure_utf8_paths()
    # Structured CLI output must remain readable on redirected legacy consoles.
    if getattr(sys.stdout, "reconfigure", None) and not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    raise SystemExit(main())
