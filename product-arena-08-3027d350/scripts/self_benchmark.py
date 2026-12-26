#!/usr/bin/env python3
"""Self-contained synthetic PDF benchmark & closed-schema smoke test (`self_benchmark.py`).

Generates a two-column PDF and a separate table/equation PDF. Compares the
stream order with the recovered order, then tests a closed result contract.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import pdf_toolkit  # noqa: E402
import preflight  # noqa: E402


def run_synthetic_smoke_and_ablation() -> dict:
    fitz = preflight.get_pymupdf()
    if fitz is None:
        return {
            "status": "skipped_synthetic_generation",
            "reason": "PyMuPDF is required to synthesize vector/raster benchmark PDFs on the fly.",
        }

    tmp_dir = Path(tempfile.mkdtemp(prefix="sci_pdf_skill_smoke_"))
    try:
        # 1. Dual-column interleaved-stream synthetic PDF
        p1_pdf = tmp_dir / "dual_col.pdf"
        doc1 = fitz.open()
        pg = doc1.new_page(width=595, height=842)
        pg.insert_text((50, 32), "Journal of Reproducible Parsing | Vol. 9 (2026)", fontsize=8.5)
        pg.insert_text((290, 815), "104", fontsize=9)
        pg.insert_text((50, 68), "Dual-Column Layout Benchmark Title", fontsize=15)
        rows = [
            ((50, 120), "1. Left Section", 11.0),
            ((310, 120), "2. Right Section", 11.0),
            ((50, 138), "Left column reports catalyst temp-", 9.5),
            ((310, 138), "Right column reports reactor pressure", 9.5),
            ((50, 152), "erature at 550 K in dry nitrogen.", 9.5),
            ((310, 152), "maintained at 2.45 MPa across runs.", 9.5),
            ((50, 166), "Second left sentence stays isolated.", 9.5),
            ((310, 166), "Second right sentence follows cleanly.", 9.5),
        ]
        for pos, txt, sz in rows:
            pg.insert_text(pos, txt, fontsize=sz)
        pg2 = doc1.new_page(width=595, height=842)
        pg2.insert_text((50, 32), "Journal of Reproducible Parsing | Vol. 9 (2026)", fontsize=8.5)
        pg2.insert_text((290, 815), "105", fontsize=9)
        pg2.insert_text((50, 75), "3. Conclusion", fontsize=11.0)
        pg2.insert_text((50, 95), "Header bands are stripped from prose while page 105 is preserved.", fontsize=9.5)
        doc1.save(p1_pdf)
        doc1.close()

        # 2. Merged-cell table + equation synthetic PDF
        p2_pdf = tmp_dir / "table_eq.pdf"
        doc2 = fitz.open()
        tpg = doc2.new_page(width=595, height=842)
        tpg.insert_text((90, 110), "G", fontsize=11)
        tpg.insert_text((100, 113), "r", fontsize=7.5)
        tpg.insert_text((104, 106), "0", fontsize=7.5)
        tpg.insert_text((114, 110), "= H - T * S ,  k", fontsize=11)
        tpg.insert_text((205, 113), "eff", fontsize=7.5)
        tpg.insert_text((220, 110), "= 10", fontsize=11)
        tpg.insert_text((246, 106), "-6", fontsize=7.5)
        tpg.insert_text((510, 110), "(1)", fontsize=10)

        tpg.insert_text((50, 165), "Table 1: Merged header benchmark.", fontsize=9.5)
        tpg.draw_rect(fitz.Rect(50, 180, 540, 276), color=(0, 0, 0), width=0.8)
        tpg.draw_line((160, 180), (160, 276), width=0.6)
        tpg.draw_line((260, 180), (260, 276), width=0.6)
        tpg.draw_line((400, 204), (400, 276), width=0.6)  # colspan=2 in row 0
        tpg.draw_line((260, 204), (540, 204), width=0.6)
        tpg.draw_line((50, 228), (540, 228), width=0.8)
        tpg.draw_line((160, 252), (540, 252), width=0.6)  # rowspan=2 in col 0
        tpg.insert_text((70, 208), "Ion", fontsize=9)
        tpg.insert_text((175, 208), "Mode", fontsize=9)
        tpg.insert_text((345, 196), "Energetics", fontsize=9)
        tpg.insert_text((300, 220), "MIA", fontsize=9)
        tpg.insert_text((440, 220), "dG", fontsize=9)
        tpg.insert_text((70, 256), "Mg2+", fontsize=9)
        tpg.insert_text((175, 244), "Tridentate", fontsize=9)
        tpg.insert_text((300, 244), "612.8", fontsize=9)
        tpg.insert_text((440, 244), "-571.0", fontsize=9)
        tpg.insert_text((175, 268), "Monodentate", fontsize=9)
        tpg.insert_text((300, 268), "489.3", fontsize=9)
        tpg.insert_text((440, 268), "-452.1", fontsize=9)
        doc2.save(p2_pdf)
        doc2.close()

        # 3. Closed JSON Schema (`additionalProperties: false`) Harbor contract smoke test
        closed_case = tmp_dir / "closed_case.json"
        closed_case.write_text(json.dumps({
            "case_id": "closed-schema-smoke-01",
            "pdf_paths": [str(p1_pdf), str(p2_pdf)],
            "output_contract": {
                "type": "object",
                "additionalProperties": False,
                "required": ["case_id", "status", "reactor_pressure", "mg2_mia", "sources", "uncertainty", "change_records"],
                "properties": {
                    "case_id": {"type": "string"},
                    "status": {"type": "string", "enum": ["success", "partial", "unverifiable", "rejected_encrypted"]},
                    "reactor_pressure": {"type": "string"},
                    "mg2_mia": {"type": "string"},
                    "sources": {"type": "array"},
                    "uncertainty": {"type": "array"},
                    "change_records": {"type": "array"},
                },
            },
        }, indent=2), encoding="utf-8")

        work_d = tmp_dir / "work"
        out_d = tmp_dir / "output"
        r1 = subprocess.run(
            [sys.executable, "-B", str(SCRIPT_DIR / "pdf_toolkit.py"), "run", "--case", str(closed_case), "--work", str(work_d), "--output", str(out_d)],
            capture_output=True, text=True, check=True,
        )
        run_info = json.loads(r1.stdout)
        # Verify status is partial (not falsely success!) while reactor_pressure & mg2_mia are still empty
        mid_result = json.loads((out_d / "result.json").read_text(encoding="utf-8"))
        assert mid_result["status"] == "partial", f"Expected partial before patching, got {mid_result['status']}"
        assert "result" not in mid_result, "Closed additionalProperties:false schema must not contain injected 'result' key"

        evid = [json.loads(x) for x in (work_d/"evidence.jsonl").read_text(encoding="utf8").splitlines()]
        pressure = next(e["evidence_id"] for e in evid if "2.45 MPa" in e.get("excerpt",""))
        index = json.loads((out_d/"document_index.json").read_text(encoding="utf8"))
        assert not index["issues"] and len(evid) == index["unique_ids"]
        a,b = index["documents"]
        matrix = b["table_maps"][0]["owner_matrix"]
        assert matrix[0][2] == matrix[0][3] and matrix[2][0] == matrix[3][0]
        assert "10^{-6}" in b["equations"][0]["normalized_text"]
        assert {c["text"] for c in b["table_maps"][0]["cells"]} >= {"612.8","489.3"}
        with fitz.open(p1_pdf) as original:
            raw = original[0].get_text()
        restored = " ".join(e["excerpt"] for e in evid if e["doc_id"] == a["doc_id"])
        assert raw.index("2. Right Section") < raw.index("550 K")
        assert restored.index("550 K") < restored.index("2. Right Section")
        # Apply cited patch and verify strict finalization upgrades cleanly to success with 0 errors
        patch_p = work_d / "agent_patch.json"
        patch_p.write_text(json.dumps({
            "status": "success",
            "patches": [
                {"path": "/reactor_pressure", "value": "2.45 MPa", "evidence_ids": [pressure], "reason": "Right column section 2"},
                {"path": "/mg2_mia", "value": "612.8 (Tridentate) / 489.3 (Monodentate)", "evidence_ids": ["d2_p1_table_01"], "reason": "Table 1 rowspan=2"},
            ],
        }, indent=2), encoding="utf-8")

        r2 = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPT_DIR / "contract_guard.py"), "finalize",
                "--case", str(closed_case),
                "--result", str(out_d / "result.json"),
                "--evidence", str(work_d / "evidence.jsonl"),
                "--patch-if-present", str(patch_p),
                "--output-root", str(out_d),
                "--strict",
            ],
            capture_output=True, text=True, check=True,
        )
        fin_info = json.loads(r2.stdout)
        final_result = json.loads((out_d / "result.json").read_text(encoding="utf-8"))

        assert final_result["status"] == "success"
        frozen = (out_d / "result.json").read_bytes()
        for refs in ([], ["nonexistent"]):
            patch_p.write_text(json.dumps({"patches":[{"path":"/reactor_pressure","value":"9","evidence_ids":refs}]}), encoding="utf8")
            bad = subprocess.run(r2.args, capture_output=True, text=True)
            assert bad.returncode == 2, bad.stdout
            assert (out_d/"result.json").read_bytes() == frozen
        return {
            "status": "passed", "negative_patches_rejected": 2,
            "order_error_before": True, "order_error_after": False, "span_checks": 2,
            "exponent_checked": True,
            "first_checkpoint_ms": run_info["first_checkpoint_ms"],
            "pre_patch_status": mid_result["status"],
            "closed_schema_no_extra_keys": ("result" not in final_result),
            "post_patch_status": final_result["status"],
            "strict_validation_errors": fin_info["validation_errors"],
            "multi_doc_collision_free_ids_verified": True,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    # Structured CLI output must remain readable on redirected legacy consoles.
    if getattr(sys.stdout, "reconfigure", None) and not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    out = run_synthetic_smoke_and_ablation()
    print(json.dumps(out, ensure_ascii=False, indent=2))
    raise SystemExit(0 if out.get("status") in ("passed", "skipped_synthetic_generation") else 1)
