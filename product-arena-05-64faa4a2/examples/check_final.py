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
    from methods import build
    import shutil
    shutil.copytree(here/"input",source,dirs_exist_ok=True)
    with contextlib.redirect_stdout(io.StringIO()):
        folio.inventory(source,w)
    p=load(here/"plan.json")
    _,f=run(p,"normal")
    assert not f,f
    q=deepcopy(p)
    ids=q["splits"][0]["ids"]
    ids["train"][0],ids["test"][0]=ids["test"][0],ids["train"][0]
    d,f=run(q,"swapped")
    assert "split_membership_mismatch" in f and "split_overlap" not in f,f
    assert "r7" in (d/"confirm.md").read_text(encoding="utf-8")
    q=deepcopy(p)
    q["passages"][4]["varied"]="metric"
    assert "contradictory_control" in run(q,"control")[1]
    q=deepcopy(p)
    q["parameters"][1]["observations"][0]["scope"]="Y"
    del q["passages"][2]["scope"]
    assert "mixed_runs_without_attribution" in run(q,"run_mix")[1]

if __name__=="__main__":
    with TemporaryDirectory() as t:
        check(Path(t))
    print("PASS")
