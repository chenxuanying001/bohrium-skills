"""Offline, standard-library checks of the delivery step using synthetic parser records."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
sys.path.insert(0, str(HERE))
import pdf_toolkit as kit
from check_contract import closed, png


def synthetic(path, work, **_):
    """Supply the same record identities as a parse, including a shared review list."""
    warnings = []
    if path.stem == "scan":
        crop = work / "crops" / "scan.png"
        crop.parent.mkdir(exist_ok=True)
        crop.write_bytes(png(75))
        warnings.append({"issue_type": "scan_review", "crop_path": "crops/scan.png"})
    table = {"table_id": "d1_t", "page": 1, "n_rows": 1, "n_cols": 1,
             "cells": [{"row": 0, "col": 0, "text": "A"}]}
    return {
        "doc_id": "doc", "doc_prefix": "d1", "status": "partial" if warnings else "success",
        "preflight": {"status": "ok", "page_count": 1}, "full_markdown": "",
        "layout": {"blocks": [], "headers_footers": [], "continuations": []},
        "tables": [table], "stitched_tables": [], "equations": [], "ocr_regions": [],
        "evidence_records": [{"evidence_id": "d1_t", "page": 1, "bbox": [1, 1, 2, 2]}],
        "uncertainty": warnings, "review_queue": warnings,
    }


def check(folder):
    work, out = folder / "work", folder / "out"
    case = folder / "case.json"
    def run(name, fields):
        source = folder / (name + ".pdf")
        source.touch()  # Only file discovery is exercised. PDF readers are not invoked.
        schema = closed({"case_id": {"type": "string"}, "status": {"type": "string"},
                         "tables": {"type": "array", "items": closed(fields)},
                         "change_records": {"type": "array", "items": closed({"stage": {"type": "string"}})}})
        case.write_text(json.dumps({"case_id": "0007", "pdf": source.name,
                                    "output_contract": schema}), encoding="utf-8")
        args = kit.build_parser().parse_args(["run", "--case", str(case), "--work", str(work),
                                              "--output", str(out)])
        buf = io.StringIO()
        with patch.object(kit, "parse_single_pdf", synthetic), patch.object(
                kit.preflight, "probe_environment", return_value={}), redirect_stdout(buf):
            assert kit.cmd_run(args) == 0
        return json.loads((out / "result.json").read_text(encoding="utf8")), json.loads(buf.getvalue())

    page = {"page": {"type": "integer"}}
    result, report = run("scan", page)
    doc, = json.loads((out / "structured_parse.json").read_text(encoding="utf8"))
    assert result["status"] == "partial" and not report["validation_errors"]
    assert doc["uncertainty"] == doc["review_queue"]
    assert doc["uncertainty"][0]["crop_path"] == "previews/scan.png"
    assert (out / "previews/scan.png").read_bytes() == png(75)
    assert doc["tables"][0]["cells"][0]["text"] == "A" and result["tables"] == [{"page": 1}]
    result, report = run("table", {**page, "cells": {"type": "array", "items": closed({"text": {"type": "string"}})}})
    assert result["tables"] == [{"page": 1, "cells": [{"text": "A"}]}]
    assert result["status"] == "success" and not report["validation_errors"]
    final = kit.contract_guard.finalize_result(case, out / "result.json", work / "evidence.jsonl", strict=True)
    assert final["status"] == "finalized" and not final["validation_errors"]
    for fields in ({**page, "missing": {"type": "string"}}, {"page": {"type": "string"}}):
        result, report = run("table", fields)
        assert result["status"] == report["status"] == "partial" and report["validation_errors"]
        assert result["tables"] == [{"page": 1}]
    print(json.dumps({"shared_preview": True, "closed_nested_items": True,
                      "full_detail_preserved": True, "missing_or_wrong_type_partial": True}))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(tmp))
