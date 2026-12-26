"""Run from any working directory. Synthetic local inputs only."""
from pathlib import Path
from tempfile import TemporaryDirectory
from copy import deepcopy
import contextlib,io,json,sys
here=Path(__file__).resolve().parent
sys.path.insert(0,str(here.parent/"scripts"))
import folio
def load(t):
    return json.loads(t.read_text(encoding="utf-8-sig"))
def check(tmp):
    w=tmp/"work"
    source=tmp/"input"
    source.mkdir()
    def run(plan,label):
        d=tmp/label
        folio.save(w/"plan.json",plan)
        with contextlib.redirect_stdout(io.StringIO()):
            build(folio.Audit(w,w/"plan.json",d))
        audit=load(d/"audit.json")
        return d,{e["code"] for e in audit["flags"]}
    from citations import build
    marker=r"\citep[see][p. 8]{bb,aa,bb}"
    text="Group "+marker+" then [@aa; @bb]."
    folio.save(source/"a.txt",text+"\n")
    folio.save(source/"b.txt","Demo 2024 Trials One\nDemo 2023 Trials Two\n")
    with contextlib.redirect_stdout(io.StringIO()):
        folio.inventory(source,w)
    refs=[dict(id=k,author="Demo",title=title,year=y,journal="Trials",refs=[sid]) for k,title,y,sid in
          [("aa","One",2024,"S00002"),("bb","Two",2023,"S00003")]]
    p=dict(references=refs,scope=["S00001"],style="latex",
           citations=[dict(sid="S00001",match=x,resolve_keys=True) for x in [marker,"[@aa; @bb]"]])
    d,f=run(p,"good")
    body=(d/"body.tex").read_text(encoding="utf-8")
    assert body.strip()==r"Group \citep[see][p. 8]{bb,aa} then \cite{aa,bb}.",body
    mapping=load(d/"crosswalk.json")
    assert mapping["first_appearance"]=={"bb":1,"aa":2}
    for point in mapping["points"]:
        i,j=point["output_range"]
        assert body[i:j]==point["to"]
    assert "manual_locator_or_narrative" in run(dict(p,style="numeric"),"notes")[1]
    q=deepcopy(p)
    q["citations"][0]["keys"]=["aa"]
    assert "citation_set_changed" in run(q,"missing")[1]
    assert "unmapped_marker" in run(dict(p,citations=p["citations"][1:]),"unmapped")[1]

if __name__=="__main__":
    with TemporaryDirectory() as t:
        check(Path(t))
    print("PASS")
