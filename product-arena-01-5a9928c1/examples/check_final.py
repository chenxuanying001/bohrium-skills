"""Small contrast tests using the real inventory, audit and output files."""
from pathlib import Path
import contextlib, io, json, sys, tempfile
ROOT=Path(__file__).resolve().parents[1]
BASE=Path(sys.argv[1]) if len(sys.argv)==2 else ROOT
sys.path.insert(0,str(BASE.resolve()/"scripts"))
import folio, alignment

# Input, candidate, expected review marker. None denotes a legitimate edit.
translation=True
terms={"pulse":"脉冲"}
orig="The first pulse lasted 4 ms [1]. The second pulse lasted 9 ms [2]."
mark="review_sentence_binding"
cases=[
 (orig,"第一个脉冲持续 9 ms [1]。第二个脉冲持续 4 ms [2]。",mark),
 ("The left pulse lasted 4 ms [1]. The right pulse lasted 9 ms [2].","左侧脉冲持续 4 ms [2]。右侧脉冲持续 9 ms [1]。",mark),
 ("A pulse may occur. The signal was stable.","出现了脉冲。信号可能稳定。",mark),
 ("The pulse uses $a$. The signal uses $b$.","脉冲采用 $b$。信号采用 $a$。",mark),
 ("The pulse was short. The signal was weak.","信号很短。脉冲很弱。",mark),
 (r"See \label{graph:main}.",r"见 \label{graph:other}。","review_document_anchors"),
 ("The wall pulse lasted 4 ms [1]. The floor pulse lasted 9 ms [2].","墙面脉冲持续 4 ms [1]。地面脉冲持续 9 ms [2]。",None),
 ("The pulse may occur. The signal was stable.","可能出现脉冲。信号稳定。",None)]

def run(tmp):
    src=tmp/"source.txt"
    src.write_text("\n".join(c[0] for c in cases),encoding="utf8")
    w=tmp/"inventory"
    folio.inventory(src,w)
    rows=[dict(id=k,after=c[1],kind="register" if not translation else "translation",
               reason="Check the attachment of the claim to its subject.") for k,c in zip(folio.records(w),cases)]
    assert len(rows)==len(cases)
    plan=tmp/"plan.json"
    folio.save(plan,dict(sentences=False,terms=terms,rows=rows))
    out=tmp/"result"
    alignment.build(folio.Audit(w,plan,out),translation)
    flags=folio.load(out/"audit.json")["flags"]
    data=folio.load(out/"alignment.json")
    assert len(data)==len(rows)
    observed=[[e["code"] for e in flags if e["item"]==row["id"]] for row in rows]
    if BASE==ROOT:
        for c,observed_row,record in zip(cases,observed,data):
            if c[2]:
                assert c[2] in observed_row,(c,observed_row)
            else:
                assert not observed_row, (c,observed_row)
        assert data[0]["sentence_alignment"]["pairs"][0]["differences"]["units"]["to"]==["9ms"]
    return {"risk_cases":sum(bool(c[2]) for c in cases),
            "flagged":sum(bool(c[2]) and bool(o) for c,o in zip(cases,observed)),
            "passed_controls":sum(not c[2] and not o for c,o in zip(cases,observed))}
if __name__=="__main__":
    with tempfile.TemporaryDirectory() as home,contextlib.redirect_stdout(io.StringIO()):
        result=run(Path(home))
    print(json.dumps(result))
