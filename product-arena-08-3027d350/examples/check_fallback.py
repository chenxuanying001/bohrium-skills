"""Exercise the regression and check that an isolated optional-stage failure retains body text."""
import tempfile, sys, json
from pathlib import Path
from unittest.mock import patch
from check_portability import create

def test(pkg,tmp,baseline):
    sys.path.insert(0,str(pkg/"scripts"))
    import pdf_toolkit as kit
    import preflight, structures_ocr
    document=tmp/"同一张表 control.pdf"
    create(document)
    original=document.read_bytes()
    results={}
    caps=preflight.probe_environment()
    if not caps["python_modules"].get("pdfplumber"):
        raise SystemExit("This regression requires pdfplumber and reportlab.")
    # Isolate only the backend choice, not extraction or coordinate handling.
    with patch.dict(sys.modules,{"pymupdf":None,"fitz":None}):
        caps=preflight.probe_environment()
        try:
            data=kit.parse_single_pdf(document,tmp/"plumber",caps)
        except NameError as exc:
            if not baseline:raise
            results["direct"]=str(exc)
        else:
            assert data["preflight"]["backend"]=="pdfplumber"
            assert len(data["tables"])==1 and data["tables"][0]["n_rows"]==4
            assert data["tables"][0]["grid_expanded"][3][2]=="14"
            assert not data["ocr_regions"]
            results["direct"]={"backend":"pdfplumber","tables":1,"last_cell":"14",
                               "status":data['status'],"evidence":len(data["evidence_records"])}
        if not baseline:
            for stage,method in [("visual_ocr","process_visual_and_ocr_regions"),
                                 ("equations","extract_equations_from_pdf"),("tables","extract_tables_from_pdf")]:
                with patch.object(structures_ocr,method,side_effect=RuntimeError("isolated stage fault")):
                    doc=kit.parse_single_pdf(document,tmp/stage,caps)
                assert doc["status"]=="partial" and doc["stage_status"][stage]["status"]=="failed"
                assert "control probe" in doc["layout"]["reading_order_markdown"]
                assert any(e["stage"]==stage for e in doc["uncertainty"] if e["issue_type"]=="extraction_stage_failed")
                if stage!="tables": assert len(doc["tables"])==1
                results[stage]="partial; body retained"
            with patch.object(structures_ocr.subprocess,"run",side_effect=structures_ocr.subprocess.TimeoutExpired("pdftoppm",45)):
                blocked={"cli_tools":{"pdftoppm":"simulated-timeout"},"python_modules":{}}
                path=tmp/"old.png"
                path.write_bytes(b"stale")
                assert not structures_ocr._render_crop_png(None,document,1,None,path,caps=blocked)
                results["render_timeout"]="no stale preview"
    assert document.read_bytes()==original
    print(json.dumps(results,ensure_ascii=False))

if __name__=="__main__":
    baseline=len(sys.argv)==3 and sys.argv[1]=="--baseline"
    pkg=Path(sys.argv[2]).resolve() if baseline else Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as t:test(pkg,Path(t),baseline)
