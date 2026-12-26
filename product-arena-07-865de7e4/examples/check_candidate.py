"""End-to-end, synthetic: staged edits and wrong-but-resolvable targets."""
from pathlib import Path
import json,sys,subprocess,shutil,tempfile
ROOT=Path(__file__).resolve().parents[1]
def check(tmp,root=ROOT,engine="none",strict=True):
    source=tmp/"original"
    shutil.copytree(ROOT/"examples/original",source)
    original={p.name:p.read_bytes() for p in source.iterdir()}
    runner=root/"scripts/texcheck.py"
    def run(src,name,*extra,code=0,compile=False):
        out=tmp/name
        call=[sys.executable,"-B",str(runner),str(src/"main.tex"),str(out),"--engine",engine if compile else "none",*map(str,extra)]
        got=subprocess.run(call,capture_output=True,timeout=170)
        assert got.returncode==code,(got.stdout[-300:],got.stderr[-300:])
        return out
    def read(p):return json.loads(p.read_text(encoding="utf-8-sig"))
    before=tmp/"before"
    shutil.copytree(ROOT/"examples/revised",before)
    f=before/"main.tex"
    s=f.read_text(encoding="utf8").replace(r"\section{Calibration}",r"\section{Calibration}\label{sec:test}")
    s=s.replace(r"\end{thebibliography}",r"\bibitem{other} A distinct reference."+"\n"+r"\end{thebibliography}")
    f.write_text(s,encoding="utf8")
    changed=tmp/"changed"
    shutil.copytree(before,changed)
    (changed/"main.tex").write_text(s.replace(r"\cite{demo}",r"\cite{other}").replace(r"\ref{eq:offset}",r"\ref{sec:test}"),encoding="utf8")
    drift=run(changed,"drift","--before",before,compile=True)
    drift_report=read(drift/"build.json")
    changes=read(drift/"science_changes.json")["changes"]
    assert not drift_report["static"]["findings"]
    if engine!="none":assert drift_report["compiled"] and not drift_report["diagnostics"]
    print("Resolvable target changes found",len(changes),"compiled",drift_report["compiled"])
    if not strict:return
    assert sorted(x["kind"] for x in changes)==["citation","reference"]
    assert all(x["before"]["line"]==x["after"]["line"]==9 for x in changes)
    (changed/"main.tex").write_text(s.replace(r"\cite{demo}",r"\cite [p. 2]{demo}"),encoding="utf8")
    loc=run(changed,"locator","--before",before)
    assert read(loc/"science_changes.json")["pending"]==1
    (changed/"main.tex").write_text(s.replace(r"\cite{demo}",r"\cite {demo}")+"\n% "+r"\cite{other}",encoding="utf8")
    control=run(changed,"control","--before",before)
    assert not read(control/"science_changes.json")["changes"]
    plan=ROOT/"examples/edits.json"
    args=["--edits",plan,"--checks",ROOT/"examples/checks.json"]
    out=run(source,"stage",*args)
    assert {p.name:p.read_bytes() for p in source.iterdir()}==original
    def files(d):return {p.name:p.read_bytes() for p in d.iterdir()}
    assert files(out/"source")==files(ROOT/"examples/revised")
    rows=read(out/"edits_applied.json")
    assert len(rows)==4 and all(x["original_sha256"]!=x["revised_sha256"] for x in rows)
    pending=read(out/"science_changes.json")["changes"]
    assert len(pending)==2
    for x in pending:
        if x["kind"]=="math":
            assert "x_i - b" in x["after"]["value"]
        else:
            assert x["kind"]=="cell" and x["after"]["value"]==str(18-2)
    checks={x["id"]:x["basis"] for x in read(ROOT/"examples/checks.json")}
    review=tmp/"review.json"
    review.write_text(json.dumps([dict(id=x["id"],basis=checks[{"cell":"high","math":"sign"}[x["kind"]]]) for x in pending]),encoding="utf8")
    clean=run(source,"verified",*args,"--review",review,compile=True)
    build=read(clean/"build.json")
    assert not build["science_review"]["pending"] and not build["static"]["findings"]
    assert all(x["ok"] for x in build["static"]["requirements"].values())
    if engine!="none":
        assert build["status"]=="compiled" and (clean/"compiled.pdf").stat().st_size>1000
    reference=read(plan)[0]
    for i,edits in enumerate((
        [dict(reference,old="the")],
        [dict(reference,line=2)],
        [dict(reference,sha256="0"*64)],
        [reference,dict(reference,id="overlap")],
        [dict(reference,file="../outside.tex")],
    )):
        bad=tmp/f"bad{i}.json"
        bad.write_text(json.dumps(edits),encoding="utf8")
        folder=run(source,f"rejected-{i}","--edits",bad,code=2)
        assert not folder.exists()
    assert files(source)==original
    print("4 exact edits, 2 files, 5 invalid plans refused, original intact, pending 0")

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as scratch:
        check(Path(scratch),engine=sys.argv[1] if len(sys.argv)>1 else "none")
