"""End-to-end checks on generated documents. No installation or network operations."""
from pathlib import Path
import json, os, shutil, subprocess, sys, tempfile, struct
from importlib.util import find_spec

ROOT = Path(__file__).resolve().parents[1]

def create(path, two=False, other_unit=False):
    from reportlab.pdfgen.canvas import Canvas
    c = Canvas(str(path), pagesize=(440, 560), invariant=1)
    for n in range(2 if two else 1):
        y = 475 if n else (159 if two else 374)
        c.setFont("Helvetica", 10)
        if n==0:
            c.drawString(44,518,"Instrument settings and stable sample labels.")
        c.drawString(45,y+12, "Table 4 (Continued)" if n else "Table 4. Trial readings")
        xs = [45,140,268,390]
        for x in xs:
            start = y-(34 if x==268 else 0)
            c.line(x,start,x,y-136)
        for row in range(5):
            c.line(140 if row==1 else 45, y-row*34,390,y-row*34)
        c.drawString(55,y-37,"Site")
        c.drawString(193,y-22,"Delay (s)" if n and other_unit else "Delay (ms)")
        c.drawString(151,y-54,"A")
        c.drawString(281,y-54,"B")
        for k in (0,1):
            v = 2*n+k+1
            for idx,s in enumerate(["Sample"+str(v),str(v*3),str(v*7)]):
                c.drawString(xs[idx]+12,y-90-k*34,s)
        if n==0 and not two:
            c.drawString(45,175,"The control probe follows the table.")
        c.showPage()
    c.save()

BOOT = r"""
import runpy,sys,os,shutil
from pathlib import Path
mode=sys.argv[1]
script=Path(sys.argv[2])
sys.path.insert(0,str(script.parent))
sys.argv=sys.argv[2:]
deny={"plumber":{"pymupdf","fitz"},"reader":{"pymupdf","fitz","pdfplumber"},
      "no_preview":{"pymupdf","fitz","pypdfium2"},"broken":{"pymupdf","fitz"},
      "pdfium":{"pymupdf","fitz"}}.get(mode,set())
if mode=="broken":
    import importlib.abc, importlib.util
    class Broken(importlib.abc.MetaPathFinder,importlib.abc.Loader):
        def find_spec(self,fullname,path,target=None):
            if fullname in deny:
                return importlib.util.spec_from_loader(fullname,self)
        def exec_module(self,module):
            raise OSError("Simulated native extension load error")
    sys.meta_path.insert(0,Broken())
else:
    for name in deny:sys.modules[name]=None
if mode in ("none","no_preview","reader","pdfium"):
    os.environ["PATH"]=""
    shutil.which=lambda *args,**kwargs:None
runpy.run_path(str(script),run_name="__main__")
"""

def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))

def probe(root,tmp,mode,name="grid"):
    pdf = tmp/(name+".pdf")
    plan = tmp/(name+"-case.json")
    plan.write_text(json.dumps({"case_id":"0007","output_contract":{
        "type":"object","required":["case_id","status","tables"],
        "properties":{"case_id":{"type":"string"},"status":{"type":"string"},"tables":{"type":"array"}},
        "additionalProperties":False}}),encoding="utf-8-sig")
    base = tmp/(mode+"-"+name)
    work, out = base/"work area",base/"export"
    run = [sys.executable,"-B","-X","utf8"]+(["-I","-S"] if mode=="none" else [])
    cmd = run+["-c",BOOT,mode,root/"scripts/pdf_toolkit.py","run","--case",plan,
               "--pdf",pdf,"--work",work,"--output",out]
    proc=subprocess.run(cmd,cwd=tmp,timeout=90,capture_output=True,encoding="utf8",errors="replace")
    assert proc.returncode==0,(mode,proc.stderr[-800:],proc.stdout[-350:])
    result=read(out/"result.json")
    doc=read(out/"structured_parse.json")[0]
    info=read(out/"document_index.json")["documents"][0]
    evidence=[json.loads(t) for t in (out/"evidence.jsonl").read_text(encoding="utf8").splitlines()]
    assert set(result)=={"case_id","status","tables"} and result["case_id"]=="0007"
    assert len(evidence)==len({e["evidence_id"] for e in evidence})
    previews=0
    for e in evidence:
        if e.get("crop_path"):
            png=(out/e["crop_path"]).read_bytes()
            assert png[:8]==b"\x89PNG\r\n\x1a\n"
            width,height=struct.unpack(">II",png[16:24])
            if e["kind"]=="table":assert 2.0<width/height<3.0,(width,height)
            previews+=1
    issues=[v.get("issue_type") for v in doc["uncertainty"]]
    valid=not {"unexpected_parser_exception","extraction_stage_failed"}.intersection(issues)
    summary={"status":result["status"],"backend":doc["preflight"].get("backend"),
             "tables":len(doc["tables"]),"evidence":len(evidence),"previews":previews,
             "issues":issues,"valid":valid}
    if mode=="none":
        assert result["status"] not in ("completed","success") and not evidence
    elif mode=="reader":
        assert doc["preflight"]["backend"]=="pypdf" and result["status"]=="partial"
        assert "control probe" in doc["full_markdown"]
        assert evidence and all(e["bbox"] is None and e["column"] is None and e["geometry"]=="page_only" for e in evidence)
    else:
        if not valid:return summary
        assert summary["backend"]==("pymupdf" if mode in ("normal","legacy") else "pdfplumber"),summary
        assert len(doc["tables"])==len(result["tables"])==(1 if name=="grid" else 2)
        for m,tbl in zip(info["table_maps"],doc["tables"]):
            grid=m["owner_matrix"]
            assert len(grid)==4 and len(grid[0])==3
            assert grid[0][1]==grid[0][2] and grid[0][0]==grid[1][0] and grid[1][1]!=grid[1][2]
            assert len(tbl["cells"])==10 and len({tuple(t["bbox"]) for t in tbl["cells"]})==10
            assert tbl["table_number"]=="4" and tbl["has_merged_cells"]
            assert tbl["grid_expanded"][2][1:]==(["3","7"] if tbl["page"]==1 else ["9","21"])
            if mode=="no_preview":
                assert not tbl.get("crop_path") and "preview_unavailable" in issues and summary["status"]=="partial"
            if mode=="pdfium":assert tbl.get("crop_path") and previews>=1
        if name=="grid":
            assert "control probe" in doc["full_markdown"]
            assert "Sample1" not in doc["layout"]["reading_order_markdown"]
        elif name=="same":
            st,=doc["stitched_tables"]
            assert st["total_data_rows"]==4 and st["header_depth"]==2
            assert [x["page"] for x in st["rows_with_provenance"] if not x["is_header"]]==[1,1,2,2]
        elif name=="changed":
            assert not doc["stitched_tables"] and "table_review" in issues
    return summary

def run(root,tmp):
    tmp.mkdir(exist_ok=True,parents=True)
    for n in ("grid","same","changed"):create(tmp/(n+".pdf"),n!="grid",n=="changed")
    # Explicitly disable UTF-8 mode and force ASCII for the child stdout pipe.
    path=tmp/"中文 路径.pdf"
    shutil.copyfile(tmp/"grid.pdf",path)
    child=subprocess.run([sys.executable,"-B",root/"scripts/pdf_toolkit.py","preflight","--pdf",path],
                         env=dict(os.environ,PYTHONIOENCODING="ascii",PYTHONUTF8="0"),
                         capture_output=True,cwd=tmp,timeout=60)
    assert child.returncode==0,child.stderr[-500:]
    assert path.name in json.dumps(json.loads(child.stdout.decode("utf-8"))["preflight"],ensure_ascii=False)
    print("PASS redirected ASCII pipe with Chinese input path",flush=True)
    cases=[("none","grid")]
    if find_spec("pymupdf") or find_spec("fitz"):
        cases.extend(("normal",n) for n in ("grid","same","changed"))
    if find_spec("pdfplumber"):
        cases.extend(("plumber",n) for n in ("grid","same","changed"))
        cases.extend([("no_preview","grid"),("broken","grid")])
        if find_spec("pypdfium2") and find_spec("PIL"):cases.append(("pdfium","grid"))
    if find_spec("pypdf"):cases.append(("reader","grid"))
    for mode,n in cases:
        info=probe(root,tmp,mode,n)
        print(mode,n,json.dumps(info),flush=True)
        assert info["valid"],info
    print("PASS",len(cases),"profiles and documents")
if __name__=="__main__":
    if not find_spec("reportlab"):
        sys.exit("ReportLab is required only for generating synthetic test documents.")
    if len(sys.argv)>1:run(ROOT,Path(sys.argv[1]).resolve())
    else:
        with tempfile.TemporaryDirectory() as tmp:run(ROOT,Path(tmp)/"兼容 test")
