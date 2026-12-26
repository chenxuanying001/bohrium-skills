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
    from argument import build
    import shutil
    shutil.copytree(here/"input",source,dirs_exist_ok=True)
    with contextlib.redirect_stdout(io.StringIO()):
        folio.inventory(source,w)
    p=load(here/"plan.json")
    p.update(style="latex",headings=dict(background="R&D_x"))
    p["claims"][0]["text"]="Rates & sites_x [@A; @B; @A]."
    out,f=run(p,"clean")
    body=(out/"manuscript.tex").read_text(encoding="utf-8")
    assert r"\section{R\&D\_x}" in body and r"Rates \& sites\_x \cite{A,B}." in body,body
    assert "[1, 2]" in (run(dict(p,style="numeric"),"numeric")[0]/"manuscript.md").read_text(encoding="utf-8")
    for file in source.rglob("*.txt"):
        text=file.read_text(encoding="utf-8").replace("Indoor work used","Indoor rates increased to").replace("protocol specifies","protocol will use")
        file.write_text(text,encoding="utf-8")
    with contextlib.redirect_stdout(io.StringIO()):
        folio.inventory(source,w)
    p["claims"][1]["text"]="Rates decreased to 10 Hz [@A]."
    p["claims"][-1]["text"]="We achieved consistent sampling."
    _,f=run(p,"risk")
    assert {"verify_effect_direction","verify_completion_against_plan"}<=f,f

if __name__=="__main__":
    with TemporaryDirectory() as t:
        check(Path(t))
    print("PASS")
