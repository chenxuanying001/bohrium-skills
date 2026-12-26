"""Build a document/section index and a loss-aware table view from extracted regions."""
from collections import Counter
import re


def ref(b):
    return {"evidence_id": b["block_id"], "page": b["page"], "bbox": b["bbox"],
            "geometry": "page_only" if b.get("has_geometry") is False else "positioned",
            "text": b["text"], "printed_page_label": b.get("printed_page_label")}


def grid(table, issues):
    """Return each coordinate's owner without fabricating duplicate observations."""
    rows, cols = table["n_rows"], table["n_cols"]
    owners, cells = {}, []
    for c in table.get("cells", []):
        y, x = c["row"], c["col"]
        ident = f"{table['table_id']}@r{y+1}c{x+1}"
        cells.append({**c, "cell_id": ident, "evidence_id": table["table_id"]})
        for i in range(y, y + c.get("row_span", 1)):
            for j in range(x, x + c.get("col_span", 1)):
                if (i, j) in owners or not (0 <= i < rows and 0 <= j < cols):
                    issues.append({"reason": "overlap_or_outside", "id": ident, "r": i, "c": j})
                    continue
                owners[i, j] = ident
    holes = rows * cols - len(owners)
    if holes:
        issues.append({"reason": "unmapped_slots", "table": table["table_id"], "count": holes})
    return {"table": table["table_id"], "page": table["page"], "cells": cells,
            "owner_matrix": [[owners.get((y, x)) for x in range(cols)] for y in range(rows)]}


def index(bundles):
    result, issues, seen = [], [], Counter()
    for b in bundles:
        layout = b["layout"]
        evidence = b["evidence_records"]
        seen.update(e["evidence_id"] for e in evidence)
        pages = set(range(1, b["preflight"].get("page_count", 0)+1))
        for e in evidence:
            if "pages" in e:
                if not set(e["pages"]) <= pages or not set(e.get("member_table_ids",[])) <= {q["table_id"] for q in b["tables"]}:
                    issues.append({"reason": "check_stitched_members", "id": e["evidence_id"]})
                continue
            if e.get("page") not in pages or (e.get("geometry") != "page_only" and len(e.get("bbox") or []) != 4):
                issues.append({"reason": "check_position", "id": e["evidence_id"]})
        for page in sorted(pages - {e.get("page") for e in evidence}):
            issues.append({"reason": "page_without_evidence", "page": page, "doc": b["doc_id"]})
        doc = {"doc_id": b["doc_id"], "sha256": b["preflight"].get("sha256"),
               "backend": b["preflight"].get("backend"),
               "backend_attempts": b["preflight"].get("backend_attempts", []),
               "page_status": layout.get("page_status", []),
               "stage_status": b.get("stage_status", {}),
               "pages": len(pages), "status": b["status"], "sections": [],
               "running_bands": [ref(x) for x in layout["headers_footers"]],
               "continuations": layout["continuations"], "stitched_tables": b["stitched_tables"],
               "equations": b["equations"], "images": b["ocr_regions"],
               "table_maps": [grid(t, issues) for t in b["tables"]]}
        for k in ("title", "byline_candidates", "affiliation_candidates", "abstract", "footnotes",
                  "references", "figures", "table_captions", "front_matter"):
            doc[k] = []
        front, abstract, back, chain = True, False, False, []
        for block in layout["blocks"]:
            kind, text = block["block_type"], block["text"].strip()
            if kind == "title":
                doc["title"].append(ref(block))
            elif kind == "section_heading":
                front, abstract = False, False
                back = bool(re.search(r"references|bibliography|参考文献", text, re.I))
                level = block.get("heading_level") or 1
                while chain and chain[-1]["level"] >= level:
                    chain.pop()
                section = {**ref(block), "level": level, "parent": chain[-1]["evidence_id"] if chain else None,
                           "member_ids": []}
                chain.append(section)
                doc["sections"].append(section)
            elif kind in ("reference", "footnote", "figure_caption", "table_caption"):
                doc[{"reference": "references", "footnote": "footnotes", "figure_caption": "figures",
                     "table_caption": "table_captions"}[kind]].append(ref(block))
            elif back and kind == "paragraph":
                doc["references"].append({**ref(block), "review": "possible continuation after bibliography heading"})
            elif kind == "abstract" or re.match(r"^(?:abstract\b|摘要)", text, re.I):
                front, abstract = False, True
                doc["abstract"].append(ref(block))
            elif abstract and kind == "paragraph" and block["page"] == 1:
                if re.match(r"^(key\s*words?|关键词|introduction|引言)\b", text, re.I):
                    abstract = False
                elif len(doc["abstract"]) < 8:
                    doc["abstract"].append({**ref(block), "review": "check abstract boundary"})
            elif front and block["page"] == 1 and kind == "paragraph":
                doc["front_matter"].append(ref(block))
                if re.search(r"university|institute|depart(?:ment|\.)|school of |laborator|学院|大学|研究所|实验室", text, re.I):
                    doc["affiliation_candidates"].append(ref(block))
                elif doc["title"] and len(text) < 220 and not re.search(r"[。.!?]$", text):
                    doc["byline_candidates"].append(ref(block))
            if chain and kind != "section_heading":
                chain[-1]["member_ids"].append(block["block_id"])
        result.append(doc)
    issues += [{"reason": "duplicate_evidence_id", "id": eid} for eid, count in seen.items() if count > 1]
    return {"documents": result, "issues": issues, "unique_ids": len(seen)}
