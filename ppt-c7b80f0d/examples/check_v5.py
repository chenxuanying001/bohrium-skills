"""Reproducible local regression on invented inputs. No remote services."""
import sys, json, tempfile, copy, csv, math, subprocess, sqlite3
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
S=ROOT/"scripts"
sys.path.insert(0,str(S))
def get(p):
    return json.loads(p.read_text(encoding="utf8"))
def put(p,v):
    p.write_text(json.dumps(v,ensure_ascii=False),encoding="utf8")
def call(sc,*args,ok=True):
    p=subprocess.run([sys.executable,"-B",S/sc,*args],capture_output=True,encoding="utf8",errors="replace")
    if (p.returncode==0)!=ok:
        raise AssertionError((p.returncode,p.stdout[-500:],p.stderr[-480:]))
    return p

from review_text import apply_reviews,outline,version
def test(tmp):
    deck={"language":"zh","slides":[{"slide_number":1,"allocated_seconds":45,"narrative_role":"key_results",
        "assertion_title":"Method comparison","bullets":["The treatment is associated with a decrease of 2.4% in the reported cohort."],
        "evidence_links":[{"section":"Outcome","page":5,"verbatim_quote_or_numbers":"Decrease of 2.4%"}],
        "visual":{"visual_id":"Fig. 3","evidence_kind":"experimental_data"}}]}
    doc=outline(deck)
    assert "translate-with-conditions" in doc["outline"][0]["review"]
    patch={"draft_sha256":doc["draft_sha256"],"edits":[{"slide":1,"title":"该队列的指标下降了 2.4%","points":["保留原比较条件。"]}]}
    revised=apply_reviews(deck,patch)
    for k in ("visual","evidence_links","allocated_seconds"):
        assert revised["slides"][0][k]==deck["slides"][0][k]
    for field,value in [("title","上升 24%"),("title","下降 2.4"),("page",9),("slide",2)]:
        p=copy.deepcopy(patch);p["edits"][0][field]=value
        try:apply_reviews(deck,p)
        except ValueError:pass
        else:raise AssertionError(field)
    try:apply_reviews(revised,patch)
    except ValueError:pass
    else:raise AssertionError("Stale draft accepted")
    print("Language cue, stale draft, unsupported figures and protected evidence checks.")

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        test(Path(tmp))
    print("PASS")
