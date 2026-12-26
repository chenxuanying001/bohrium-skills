"""Offline, synthetic comparison. Use --baseline PATH to inspect an earlier skill."""
import csv, json, sys, subprocess, tempfile
from copy import deepcopy
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]

def load(p):
    return json.loads(p.read_text(encoding="utf-8-sig"))

def save(p,obj):
    p.write_text(json.dumps(obj,ensure_ascii=False),encoding="utf8")

def command(root,tool,*args):
    proc=subprocess.run([sys.executable,"-B",str(root/"scripts"/tool),*map(str,args)],
                        capture_output=True,encoding="utf8",errors="replace",timeout=60)
    assert proc.returncode==0,(proc.stdout,proc.stderr)
    return proc.stdout

def rows(p):
    with p.open(encoding="utf-8-sig",newline="") as f:
        return list(csv.DictReader(f))

def index(root,tmp):
    work=tmp/"work"
    command(root,"folio.py","index",tmp/"input",work)
    return work,[json.loads(x) for x in (work/"sources.jsonl").read_text(encoding="utf8").splitlines()]

def run(root,tmp,script,plan,name):
    save(tmp/(name+".json"),plan)
    command(root,script,tmp/"work",tmp/(name+".json"),tmp/name)
    return tmp/name

def probe(root,tmp):
    folder=tmp/"input"
    folder.mkdir()
    winter="In winter, Sensor A was 4 ms higher than Sensor B."
    summer="In summer, Sensor A was 7 ms higher than Sensor B."
    caution="Measurements were confined to one chamber."
    paragraphs=["Preamble. "+winter+" "+caution,"Preamble. "+summer+" "+caution,
                "In spring, Sensor A showed no difference from Sensor B."]
    save(folder/"report.json",{"source_id":"Q","citation":"Clock report | Team East | Team West | 2024 | v2",
            "paragraphs":[{"paragraph_id":f"p{i}","text":s} for i,s in enumerate(paragraphs)]})
    work,src=index(root,tmp)
    ref=lambda t:next(r["id"] for r in src if t in r["text"])
    papers={"Q":{"source_id":"Q","file":"report.json","title":"Clock report","authors":["Team East","Team West"],
                 "year":2024,"version":"v2","refs":[ref("Clock report")]}}
    claims=[]
    for season,value,line in [("winter",4,winter),("summer",7,summer)]:
        claims.append({"id":season,"paper":"Q","subject":"Sensor A","object":"Sensor B","predicate":"higher_than",
             "condition":season,"condition_mention":season,"value":value,"unit":"ms","text":line,"support":"direct",
             "polarity":"positive","modality":"observed","confidence":"high","basis":"Season-specific comparison.",
             "refs":[{"id":ref(t),"quote":t+" "+caution} for t in (winter,summer)]})
    null=dict(claims[0],id="spring",condition="spring",condition_mention="spring",predicate="no_difference",
              polarity="null",text=paragraphs[2],refs=[ref(paragraphs[2])],basis="Null observation.")
    for k in ("value","unit"):
        del null[k]
    claims.append(null)
    plan={"papers":papers,"claims":claims}
    out=run(root,tmp,"nanopub.py",plan,"ready")
    data=load(out/"claims.json")["claims"]
    assert len(data)==3 and len({x["uid"] for x in data})==3
    assert data[-1]["polarity"]=="null" and "comparison_focus" not in data[-1]
    assert all(len(x["anchors"])==2 and all(caution in r["quote"] for r in x["anchors"]) for x in data[:2])
    def pinpoint(x):
        f=x.get("comparison_focus")
        if not f:
            return False
        a=x["anchors"][f["anchor_index"]]
        text=next(r["text"] for r in src if r["id"]==f["id"])
        return a["id"]==f["id"] and f["quote"]==x["text"]==text[f["start"]:f["end"]]
    trig=(out/"claims.trig").read_text(encoding="utf8")
    matches=all(pinpoint(x) for x in data[:2])
    rpt={"three_claims_keep_null_and_context":True,"two_precise_sentences":matches,
         "focus_in_trig":trig.count("ex:comparisonFocus ")==2,"ordered_authors":trig.count("ex:position ")==6}
    plan["claims"].reverse()
    for x in plan["claims"]:
        x["refs"].reverse()
    again=run(root,tmp,"nanopub.py",plan,"reversed")
    assert {x["uid"]:x.get("comparison_focus") for x in data}=={
       x["uid"]:x.get("comparison_focus") for x in load(again/"claims.json")["claims"]}
    rpt["stable_on_reordering"]=True
    try:
        import rdflib
    except (ImportError,OSError):
        rdflib=None
    if rdflib and str(rdflib.__version__).startswith("7."):
        command(root,"readback.py",out)
        altered=trig.replace('ex:confidence "high"','ex:confidence "low"',1)
        assert altered!=trig
        (out/"claims.trig").write_text(altered,encoding="utf8")
        ret=subprocess.run([sys.executable,"-B",str(root/"scripts/readback.py"),str(out)],capture_output=True)
        rpt["confidence_change_detected"]=ret.returncode!=0 and b"AssertionError" in ret.stderr
    return rpt

if __name__=="__main__":
    prior=len(sys.argv)==3 and sys.argv[1]=="--baseline"
    with tempfile.TemporaryDirectory() as temp:
        report=probe(Path(sys.argv[2]).resolve() if prior else ROOT,Path(temp))
        print(json.dumps(report,ensure_ascii=False))
        if not prior:
            assert all(report.values()),report
