"""Local repro. Produce a synthetic two-column page and check content, anchors and footnotes."""
from pathlib import Path
import json,sys,tempfile
try:
    import pymupdf as fitz
except ImportError:
    import fitz
def create(p):
    with fitz.open() as d:
        for page_no in (1,2):
            pg=d.new_page(width=600,height=800)
            pg.insert_text((52,62),"Evidence and reading order",fontname="hebo",fontsize=17)
            for n in range(29):
                yy=113+n*18
                for x,kind in [(48,"Left"),(320,"Right")]:
                    pg.insert_text((x,yy),f"{kind} column record {n+1:02d} was checked on day {page_no}.",fontsize=10)
            lx,rx=(48,320) if page_no==1 else (320,48)
            pg.draw_line((lx,651),(lx+142,651),color=(0,0,0),width=.8)
            pg.insert_text((lx,667),f"* Note starts on page {page_no}.",fontsize=8)
            pg.insert_text((lx,678),f"Second note line on page {page_no}.",fontsize=8)
            for n in range(4):
                pg.insert_text((rx,666+n*18),f"Endpoint {page_no}.{n+1} belongs to the article body.",fontsize=10)
            pg.insert_text((294,771),str(page_no),fontsize=10)
        pg=d.new_page(width=600,height=800)
        for n in range(11):
            pg.insert_text((48,124+n*35),"Regular body size with a journal divider, also above a body paragraph.",fontsize=11)
        pg.draw_line((48,642),(246,642),color=(0,0,0),width=.8)
        pg.insert_text((48,667),"Discussion remains in the main article after a short decorative rule.",fontsize=11)
        d.save(p)
def check(directory,strict=True):
    import preflight,layout_engine
    p=directory/'mixed.pdf'
    create(p)
    profile=preflight.inspect_pdf(p,preflight.probe_environment())
    layout=layout_engine.extract_document_layout(p,profile)
    main=layout["blocks"]
    notes=layout["footnotes"]
    text=" ".join(x["text"] for x in main if x["block_type"]!="footnote")
    ft=" ".join(x["text"] for x in notes)
    counts=[text.count(f"Endpoint {page}.{n} belongs") for page in (1,2) for n in range(1,5)]
    result={"body_endpoints":sum(counts),"footnote_endpoints":ft.count("Endpoint "),"notes":len(notes),"note_continuations":ft.count("Second note"),"after_rule":"Discussion remains" in text,"note_text_in_body":"Note starts" in text,"pages":[n["page"] for n in notes]}
    print(json.dumps(result))
    if strict:
        assert counts==[1]*8 and result["footnote_endpoints"]==0 and not result["note_text_in_body"]
        assert result["after_rule"] and result["note_continuations"]==2 and result["pages"]==[1,2]
        assert all(len(n["bbox"])==4 and n["block_id"] for n in notes)
        assert notes[0]["bbox"][2]<300 and notes[1]["bbox"][0]>300
if __name__=="__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(tmp))
