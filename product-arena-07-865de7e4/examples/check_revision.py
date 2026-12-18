"""Synthetic two-file TeX project. No engine needed for the parsing assertions."""
from pathlib import Path
import json,sys,tempfile
def fixture(d):
    d.mkdir(parents=True,exist_ok=True)
    (d/"main.tex").write_text(r"""\documentclass[11pt]{article}
\title{Reading a calibration curve}
\author{Synthetic validation}
\date{}
\begin{document}
\maketitle
\section{Calibration}
\label{sec:curve}
The rule in Section~\ref{
 sec:curve} uses the offset from the instrument card~\cite[
 pp.~2--3]{card}.
\input{
 details}
Literal syntax: \verb|\ref{ghost}| and \verb|\cite{demo}|.
\begin{verbatim}
\label{ghost}
\ref{not-real}
\cite{not-a-key}
\end{verbatim}
\newpage
\section{Checks}
The high reading was 18 mm. After subtracting the offset it was 16 mm.
\begin{thebibliography}{9}
\bibitem{card} A. Example. Instrument card. Illustrative data.
\end{thebibliography}
\end{document}
""".replace("\\ref{\n sec:curve}","\\ref\n {sec:curve}").replace("\\input{\n details}","\\input\n {details}"),encoding="utf-8")
    (d/"details.tex").write_text(r"""\[
y_i = x_i - b
\]
Here \(b=2\) mm.
""",encoding="utf-8")
def probe(d,strict=True):
    from texcheck import lint
    fixture(d)
    good=lint(d,"main.tex",[])
    p=d/"main.tex"
    text=p.read_text(encoding="utf-8")
    p.write_text(text.replace("{sec:curve} uses","{ghost} uses").replace("]{card}","]{absent}") + "\n",encoding="utf-8")
    bad=lint(d,"main.tex",[])
    p.write_text(text,encoding="utf-8")
    def pairs(x):return [[f["code"],f["detail"],f["line"]] for f in x["findings"]]
    data={"visited":good["visited"],"clean":pairs(good),"modified":pairs(bad)}
    print(json.dumps(data))
    if strict:
        assert len(good["visited"])==2 and not good["findings"]
        assert good["citations"]==[("card","main.tex",10)]
        assert good["references"]==[("sec:curve","main.tex",9)]
        assert pairs(bad)==[["undefined_reference","ghost",9],["undefined_citation","absent",10]]
if __name__=="__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
    with tempfile.TemporaryDirectory() as tmp:
        probe(Path(tmp))
