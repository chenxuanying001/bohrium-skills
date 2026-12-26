"""Offline real PDF fixture. Requires reportlab and pdfplumber. PyMuPDF and pypdf optional."""
from pathlib import Path
from unittest.mock import patch
from collections import Counter
import importlib.util, json, re, sys, tempfile

def create_fixture(path):
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    doc=Canvas(str(path),pagesize=(600,800))
    def draw(x,y,t,size=10,font="Helvetica"):
        doc.setFont(font,size)
        doc.drawString(x,800-y,t)
    order=[]
    for band,cols in enumerate(((36,316),(36,222,408),(36,316))):
        y=86+band*221
        if band:
            heading=["Results","Conclusion"][band-1]
            doc.setFont("Helvetica-Bold",14)
            doc.drawCentredString(300,800-y+37,heading)
            order.append((heading,0))
        for j in range(6):
            for k,x in reversed(list(enumerate(cols,1))):
                suffix="controlled observation." if len(cols)==3 else "controlled observation in the same cohort."
                draw(x,y+18*j,f"B{band}{k}{j} {suffix}",9)
        order.extend((f"B{band}{k}{j}",k) for k in range(1,len(cols)+1) for j in range(6))
    doc.showPage()
    for j in range(7):
        for k,x in ((2,316),(1,36)):
            if (j,k)==(2,1):
                draw(x,110+j*17,"Methods",12,"Helvetica-Bold")
            else:
                draw(x,110+j*17,f"C{k}{j} Normal text within an independent group.",10)
    order.extend(("Methods" if (j,k)==(2,1) else f"C{k}{j}",k) for k in (1,2) for j in range(7))
    # A repeated glyph layer and reserved table/formula regions in the left column.
    for i in range(2):
        draw(36,300,"DUPLICATE layer.")
    draw(36,350,"TABLEVALUE")
    draw(36,380,"EQVALUE")
    draw(316,350,"RIGHTSIDE is outside the table.")
    draw(316,380,"RIGHTMORE is outside the equation.")
    doc.line(36,150,169,150)
    draw(36,677,"* FOOTSTART applies only here.",8)
    draw(36,689,"FOOTEND is part of the same note.",8)
    draw(316,677,"RIGHTBODY remains ordinary body prose.")
    draw(316,693,"RIGHTTAIL is not part of the footnote.")
    doc.showPage()
    draw(50,120,"测量记录",10,"STSong-Light")
    draw(90,120,"A12",10)
    draw(50,137,"条件保持一致。",10,"STSong-Light")
    draw(50,204,"Independent English response.",10)
    doc.showPage()
    doc.showPage()
    doc.save()
    return order

def run(folder,strict=True):
    import layout_engine as engine
    path=folder/"sample.pdf"
    order=create_fixture(path)
    profile=dict(exists=True,doc_id="fixture",pages=[
        dict(page=i+1,pdf_page_index=i,width=600,height=800,classification="digital" if i<3 else "empty")
        for i in range(4)])
    def parse(backend):
        caps={"python_modules":{backend:True},"cli_tools":{}}
        return engine.extract_document_layout(path,dict(profile,backend=backend),
            {2:[[30,334,185,355]]},{2:[[30,365,185,385]]},caps)
    reports={}
    native=engine.get_pymupdf()
    for backend in ("pdfplumber","pymupdf"):
        if backend=="pymupdf" and native is None:
            continue
        with patch.object(engine,"get_pymupdf",lambda *args:native if backend=="pymupdf" else None):
            result=parse(backend)
        blocks=result["blocks"]
        body="\n".join(b["text"] for b in blocks if b["block_type"]!="footnote")
        notes="\n".join(b["text"] for b in result["footnotes"])
        pairs=[(token,b["column"]) for b in blocks
               for token in re.findall(r"B\d{3}|C\d{2}|Methods|Results|Conclusion",b["text"])]
        reports[backend]=dict(order_correct=sum(x==y for x,y in zip(pairs,order)),expected=len(order),
            all_once=Counter(x for x,_ in pairs)==Counter(x for x,_ in order),
            local=("Methods",1) in pairs,
            note=(notes.count("FOOTSTART")==notes.count("FOOTEND")==1 and "FOOT" not in body
                  and "RIGHTBODY" in body and "RIGHTTAIL" in body and "RIGHT" not in notes),
            deduplicated=body.count("DUPLICATE")==1 and "DDUUPP" not in body,
            reserved=all(k not in body for k in ("TABLEVALUE","EQVALUE")) and all(k in body for k in ("RIGHTSIDE","RIGHTMORE")),
            mixed="测量记录A12" in body.replace(" ","") and "条件保持一致。" in body,
            empty=not any(b["page"]==4 for b in blocks) and bool(result.get("page_status")) and
                result["page_status"][3]["status"]=="empty",
            distinct=len({b["block_id"] for b in blocks})==len(blocks))
    if importlib.util.find_spec("pypdf"):
        with patch.object(engine,"get_pymupdf",lambda *args:None):
            res=parse("pypdf")
        reports["plain_text"]=bool(res["blocks"]) and all(b.get("has_geometry") is False
            and b["confidence"]<=.55 and b["warnings"] for b in res["blocks"])
    # A simulated CLI exercises both Poppler formats, not installation of Poppler.
    def simulated(args,**kwargs):
        from types import SimpleNamespace
        if "-layout" in args:
            return SimpleNamespace(returncode=0,stdout="Raw only\nSample end".encode())
        if "-bbox-layout" in args:
            return SimpleNamespace(returncode=0,stdout=(
                '<html xmlns="http://www.w3.org/1999/xhtml"><body><doc><page width="600" height="800">'
                '<line><word xMin="32" xMax="70" yMin="60" yMax="70">Study</word>'
                '<word xMin="73" xMax="98" yMin="60" yMax="70">A</word></line>'
                '</page></doc></body></html>').encode())
        return SimpleNamespace(returncode=0,stdout=(
            '<pdf2xml><page width="600" height="800">'
            '<text left="32" top="60" width="66" height="10">Study A</text>'
            '</page></pdf2xml>').encode())
    def cli(name):
        one=dict(profile,backend="poppler_cli",poppler_tool=name,pages=profile["pages"][:1])
        return engine.extract_document_layout(path,one,caps={"cli_tools":{name:"offline-placeholder"}})
    with patch.object(engine,"get_pymupdf",lambda *args:None),patch.object(engine.subprocess,"run",side_effect=simulated):
        for name in ("pdftotext","pdftohtml"):
            sample=cli(name)
            reports[name+"_simulated"]=bool(sample["blocks"]) and (
                 sample["blocks"][0]["text"]=="Study A" and sample["blocks"][0]["bbox"]==[32,60,98,70])
    if strict:
        from types import SimpleNamespace
        with patch.object(engine,"get_pymupdf",lambda *args:None),patch.object(engine.subprocess,"run",
             side_effect=[SimpleNamespace(returncode=0,stdout=b"invalid xml"),SimpleNamespace(returncode=0,stdout=b"Raw only\nSample end")]):
            txt_result=cli("pdftotext")
        assert txt_result["page_status"][0]["status"]=="text_only"
        assert txt_result["blocks"][0]["raw_lines"]==["Raw only","Sample end"]
        assert reports["pdftotext_simulated"] and reports["pdftohtml_simulated"]
    join=engine._join_lines_dehyphenate
    cases=[("co-","author","co-author"),("cross-","section","cross-section"),
           ("develop-","ment","development"),("温度保持","恒定。","温度保持恒定。")]
    reports["joins"]=sum(join([dict(text=l),dict(text=r)])==(t,[l,r]) for l,r,t in cases)
    print(json.dumps(reports,ensure_ascii=False))
    if strict:
        for key,r in reports.items():
            if isinstance(r,dict):
                assert r["order_correct"]==r["expected"] and all(r.values()),r
        assert reports["joins"]==len(cases) and reports.get("plain_text",True)
    return reports

if __name__=="__main__":
    baseline=len(sys.argv)==3 and sys.argv[1]=="--baseline"
    root=Path(sys.argv[2]).resolve() if baseline else Path(__file__).resolve().parents[1]
    sys.path.insert(0,str(root/"scripts"))
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp),not baseline)
