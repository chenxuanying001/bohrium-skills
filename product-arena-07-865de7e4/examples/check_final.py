"""Offline regression using real source files and the static audit CLI."""
import json, subprocess, sys, tempfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
MAIN=r"""\documentclass{article}
\usepackage{siunitx}
\begin{document}
\input{readings}
\end{document}
"""
DATA=r"""The delay was -1.20e-3~ms at 25\,K with 40\% recovery.
The yield was \qty[round-mode=places]{3.40}{\milli\gram\per\litre}.
The interval was \SIrange{1.2}{2.8}{\second}.
% Calibration 11 ms and \qty{8}{\metre}
\verb|12 ms|
\begin{verbatim}
13 ms
\end{verbatim}
\hspace{5mm}
\(\qty{8}{\second}\)
\begin{tabular}[t]{p{2cm}cc}
{Probe \& type} & \shortstack{Time\\(s)} & Dose \\
\hline
A \& B & \shortstack{Fast\\Slow} &
\qty{4}{\milli\gram} \\[1mm]
B & $5\,\mathrm{s}$ & 9 mg \\
\end{tabular}
"""
def experiment(root,tmp):
    base=tmp/"base"
    revised=tmp/"revised"
    for d in (base,revised):
        d.mkdir()
        (d/"main.tex").write_text(MAIN,encoding="utf8")
        (d/"readings.tex").write_text(DATA,encoding="utf8")
    def run(text,name,review=None):
        (revised/"readings.tex").write_text(text,encoding="utf8")
        out=tmp/name
        cmd=[sys.executable,"-B",str(root/"scripts/texcheck.py"),str(revised/"main.tex"),str(out),
             "--before",str(base),"--engine","none"]
        if review:
            f=tmp/"approval.json"
            f.write_text(json.dumps(review),encoding="utf8")
            cmd.extend(["--review",str(f)])
        ret=subprocess.run(cmd,capture_output=True)
        assert ret.returncode==0,ret.stderr
        return json.loads((out/"science_changes.json").read_text(encoding="utf8"))
    clean=(DATA.replace("11 ms","66 s").replace("12 ms","2 s").replace("13 ms","3 s")
           .replace("5mm","8mm").replace("2cm","3cm").replace("1mm","5mm")
           .replace("~ms",r"\,ms").replace(r"25\,K","25 K"))
    neutral=run(clean,"formatting")
    altered=(clean.replace("-1.20e-3","1.20e-3").replace("40\\%","41\\%")
             .replace(r"\milli\gram\per",r"\micro\gram\per").replace("2.8","3.8")
             .replace(r"\qty{8}{\second}",r"\qty{7}{\second}")
             .replace("Fast","Slowest").replace(r"\qty{4}",r"\qty{6}").replace("$5","$9"))
    report=run(altered,"changed")
    changes=report["changes"]
    groups={k:[x for x in changes if x["kind"]==k] for k in ("measurement","cell","math")}
    print(json.dumps({"changes":len(changes),"groups":{k:len(v) for k,v in groups.items()},
                      "neutral":neutral["pending"]}))
    assert not neutral["changes"]
    assert report["pending"]==8 and len(groups["measurement"])==4 and len(groups["math"])==1
    assert sorted(x["before"]["line"] for x in groups["measurement"])==[1,1,2,3]
    assert sorted(x["before"]["line"] for x in groups["cell"])==[14,15,16]
    assert all(x["after"]["file"]=="readings.tex" for x in changes)
    assert any(r"A\&B/\shortstack{Time\\(s)}" in x["key"] for x in groups["cell"])
    inserted=run("Repeat 6 ms. "+DATA,"inserted")
    assert inserted["pending"]==1 and inserted["changes"][0]["before"] is None
    assert inserted["changes"][0]["after"]["value"]=="6 ms"
    # Test option and column parsing without requiring the corresponding TeX packages.
    sys.path.insert(0,str(root/"scripts"))
    from science import scan
    for env,width in (("tabular*",r"{\linewidth}"),("tabularx",r"{0.8\linewidth}"),("longtable","")):
        table=(r"\begin{"+env+"}"+width+r"[t]{p{2cm}c}{A \& B}&{Dose}\\"
               r"{X} & \shortstack{a\\b}\tabularnewline\end{"+env+"}")
        values=scan("table.tex",table)
        assert [t[1] for t in values]==["header","cell"]
        assert list(values.values())[0]["value"]==r"{A \& B} & {Dose}"
    header=run(DATA.replace("Probe","Sample"),"header")
    assert len(header["changes"])==1 and header["changes"][0]["kind"]=="header"
    check=next(x for x in groups["measurement"] if x["key"]=="prose")
    approval=[{"id":check["id"],"basis":"Confirmed against the synthetic change request."}]
    assert run(altered,"one",approval)["pending"]==7
    expired=run(altered.replace(check["after"]["value"],"3 ms"),"stale",approval)
    assert expired["pending"]==8 and expired["stale"]==[check["id"]]
    print("Checked wrapped cells, escaped separators, header, line numbers and review invalidation.")

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as folder:
        experiment(ROOT,Path(folder))
