"""Small contrast tests using the real inventory, audit and output files."""
from pathlib import Path
import contextlib, io, json, sys, tempfile
ROOT=Path(__file__).resolve().parents[1]
BASE=Path(sys.argv[1]) if len(sys.argv)==2 else ROOT
sys.path.insert(0,str(BASE.resolve()/"scripts"))
import folio, alignment

# Input, candidate, expected review marker. None denotes a legitimate edit.
translation=False
terms={"Alpha":"Alpha","Beta":"Beta"}
mark="review_predicate_scope"
cases=[
 ("Alpha rose by 4% and Beta rose by 9%.","Alpha rose by 9% and Beta rose by 4%.",mark),
 ("Alpha may rise and Beta rose.","Alpha rose and Beta may rise.",mark),
 ("Alpha did not rise and Beta rose.","Alpha rose and Beta did not rise.",mark),
 ("Alpha inhibits Beta.","Beta inhibits Alpha.","review_claim_roles"),
 ("Some samples were stable.","All samples were stable.","review_scope_words"),
 ("Alpha predicts Beta.","Alpha activates Beta.","review_claim_roles"),
 ("Alpha inhibits Beta.","Beta was inhibited by Alpha.",None),
 ("Alpha rose by 4% and Beta rose by 9%.","Beta rose by 9% and Alpha rose by 4%.",None),
 ("Some samples was stable.","Some samples were stable.",None)]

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
        assert data[3]["claim_scope"]["after"]["roles"][0]["agent"]=="Beta"
    return {"risk_cases":sum(bool(c[2]) for c in cases),
            "flagged":sum(bool(c[2]) and bool(o) for c,o in zip(cases,observed)),
            "passed_controls":sum(not c[2] and not o for c,o in zip(cases,observed))}
if __name__=="__main__":
    with tempfile.TemporaryDirectory() as home,contextlib.redirect_stdout(io.StringIO()):
        result=run(Path(home))
    print(json.dumps(result))
