"""Exercise real file outputs using invented research fragments. No network."""
import contextlib, csv, io, json, sys, tempfile
from pathlib import Path
HERE=Path(__file__).resolve().parents[1]
ROOT=Path(sys.argv[1]).resolve() if len(sys.argv)>1 else HERE
sys.path.insert(0,str(ROOT/"scripts"))
import folio

def read(path):
    return path.read_text(encoding="utf-8-sig")
def sliced(content,span):
    return content[slice(*span)]

def test(home):
    src,w,o=home/"src",home/"work",home/"out"
    src.mkdir()
    import citations
    folio.save(src/"a.md","A delay was observed. A pulse persisted [12].\n脉冲持续。 \nWindow closed [9].")
    folio.save(src/"b.txt","Q. North, Window, 2021, Journal X.\nR. West, Timing, 2022, Journal Y.")
    folio.save(src/"c.txt","Timing showed a delay.\nA pulse persisted after closure.")
    folio.inventory(src,w)
    data=folio.records(w)
    def select(name):
        return [k for k,v in data.items() if v["file"]==name]
    x,y,z=select("a.md")
    n,m=select("b.txt")
    g,h=select("c.txt")
    def cite(sid,match,key,where="replace"):
        ref=g if key=="clock" else h
        return dict(sid=sid,match=match,keys=[key],where=where,
                    support={key:dict(refs=[ref],status="direct",basis="Synthetic quoted observation.")})
    refs=[dict(id="clock",author="R. West",year=2022,title="Timing",journal="Journal Y",refs=[m]),
          dict(id="pulse",author="Q. North",year=2021,title="Window",journal="Journal X",refs=[n])]
    edits=[cite(x,". A pulse","clock","before"),cite(x,"[12]","pulse"),cite(y,"脉冲持续","pulse","after"),
           dict(sid=z,match="[9]",keys=[],delete_reason="Remove unsupported reference.")]
    plan=dict(references=refs,scope=[x,y,z],style="numeric",citations=edits)
    def generate():
        folio.save(w/"plan.json",plan)
        citations.build(folio.Audit(w,w/"plan.json",o))
        cross=folio.load(o/"crosswalk.json")
        doc=read(o/("body.tex" if plan["style"]=="latex" else "manuscript.md"))
        return doc,cross,folio.load(o/"audit.json")["flags"]
    def exact(doc,links):
        return all("document_range" in p and sliced(doc,p["document_range"])==p["marker"] and
            sliced(data[p["sid"]]["text"],p["anchor_range"])==p["anchor"] for p in links["points"])
    def back(doc,links):
        idx=links.get("bibliography_index",{})
        return set(idx)=={"clock","pulse"} and all(links["records"][k]["title"] in
               sliced(read(o/v["file"]),v["range"]) for k,v in idx.items()) and all(
               "document_range" in p and sliced(doc,p["document_range"])==p["marker"] for
               pts in links["citation_index"].values() for p in pts)
    doc,links,flags=generate()
    bodies=doc.split("\n\n##")[0].split("\n\n")
    measures=dict(english=bodies[0]=="A delay was observed [1]. A pulse persisted [2].",
                  chinese=bodies[1].strip()=="脉冲持续[2]。",deletion=bodies[2]=="Window closed.",
                  source_and_final_lookup=exact(doc,links),references=back(doc,links),no_flags=not flags)
    plan["scope"]=[y,x,z]
    doc,links,flags=generate()
    measures["reordered"]=links["first_appearance"]=={"pulse":1,"clock":2} and exact(doc,links) and back(doc,links) and not flags
    for style in ("author-year","superscript","latex"):
        plan["style"]=style
        doc,links,flags=generate()
        measures[style]=exact(doc,links) and back(doc,links) and not flags
    return measures

if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="case ") as tmp,contextlib.redirect_stdout(io.StringIO()):
        result=test(Path(tmp))
    print(json.dumps(result,ensure_ascii=False))
    if ROOT==HERE:
        assert all(result.values()),result

