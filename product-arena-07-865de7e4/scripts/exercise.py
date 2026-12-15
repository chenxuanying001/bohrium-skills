"""Regression fixtures for the supplied illustrative TeX project."""
import json,subprocess,sys,tempfile
from pathlib import Path
from folio import load
from texcheck import diagnostics
here=Path(__file__).resolve().parent
example=here.parent/"examples"
def execute(work,engine):
    for folder in ["original","revised"]:
        state=work/folder
        command=[sys.executable,"-B",str(here/"texcheck.py"),str(example/folder/"main.tex"),str(state),"--checks",str(example/"checks.json")]
        if folder=="revised":
            command+=["--before",str(example/"original"),"--engine",engine]
        run=subprocess.run(command,capture_output=True,text=True,timeout=290)
        if not (state/"build.json").is_file():
            raise RuntimeError(run.stderr)
        result=load(state/"build.json")
        findings=result["static"]["findings"]
        if folder=="original":
            assert run.returncode==2 and len(findings)==4
            assert {f["code"] for f in findings}=={"undefined_reference","undefined_citation","required_content"}
        else:
            assert not findings and run.returncode==0,(run.stdout,run.stderr,result["diagnostics"])
            assert "x_i - b" in (state/"changes.diff").read_text(encoding="utf8")
            assert len(result["static"]["visited"])==2
            if engine!="none":
                assert result["compiled"] and (state/"compiled.pdf").stat().st_size>1000
        print(folder,result["status"],len(findings),"static issues",len(result["diagnostics"]),"log alerts")
    flags=list(diagnostics("! Undefined control sequence.\nl.7 \\unknownmacro\nLaTeX Warning: Citation 'missing' on page 1 undefined\nOverfull \\hbox (2.0pt too wide)"))
    assert [f["class"] for f in flags]==["macro","citation","layout"]
    print("Diagnostic classes verified")
if __name__=="__main__":
    engine=sys.argv[1] if len(sys.argv)>1 else "none"
    if len(sys.argv)>2:
        directory=Path(sys.argv[2])
        directory.mkdir(parents=True,exist_ok=True)
        execute(directory,engine)
    else:
        with tempfile.TemporaryDirectory() as d:
            execute(Path(d),engine)
