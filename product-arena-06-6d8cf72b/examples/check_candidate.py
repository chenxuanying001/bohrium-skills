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
    # Headings deliberately follow child records. Both papers reuse paragraph numbers.
    def article(label,num):
        return {"source_id":label,"sections":[{"subsections":[
            {"paragraphs":[{"paragraph_id":"M","text":"Measurements ran indoors."}],"title":"Protocol"},
            {"paragraphs":[{"paragraph_id":"R","text":f"Delay was {num} ms indoors."}],"title":"Timing"}],
            "title":"Bench study"}]}
    save(folder/"corpus.json",{"articles":[article("East",3),article("West",8)]})
    work,src=index(root,tmp)
    cards=[]
    for i,num in enumerate((3,8)):
        def choose(s):
            return next(x["id"] for x in src if x["loc"]["pointer"].startswith(f"/articles/{i}/")
                        and s in x["text"])
        m,r=choose("Measurements"),choose("Delay")
        cards.extend([{"id":"m"+str(i),"field":"method","text":"Indoor protocol","conditions":"bench",
                       "refs":[m]},
                      {"id":"r"+str(i),"field":"result","text":f"Delay was {num} ms.","conditions":"indoor trial",
                       "metric":"delay","value":num,"unit":"ms","tags":["lag"],"refs":[r,m],
                       "links":["m"+str(i)]}])
    plan={"papers":["corpus.json"],"fields":["method","result"],"cards":cards,"aliases":{"delay":["lag","时延"]}}
    out=run(root,tmp,"notes.py",plan,"one")
    data=load(out/"cards.json")["cards"]
    assert len(data)==4 and sum(len(c["anchors"]) for c in data)==6
    def search(*args):
        return [json.loads(t)["id"] for t in command(root,"notes.py","query",out/"cards.json",*args).splitlines()]
    assert set(search("时延"))=={"r0","r1"}
    ev=rows(out/"evidence.csv") if (out/"evidence.csv").exists() else []
    summary=rows(out/"comparison.csv")
    report={"four_cards_six_quotes":True,"alias_retrieval":True,
            "all_sections":all(x["path"]==["Bench study","Timing" if x["field"]=="result" else "Protocol"] for x in data),
            "per_anchor_paths":len(ev)==6 and sum(r["section"]=="Bench study › Protocol" for r in ev)==4,
            "conditions_preserved":"indoor trial" in summary[0]["result"],
            "no_cross_paper_conflict":"conflicting_values" not in [x["code"] for x in load(out/"audit.json")["flags"]],
            "metadata_keys_not_matched":not search("anchors")}
    if all(x.get("source_id") for x in data):
        assert search("时延","--source","East","--related")==["r0","m0"]
        assert search("R","--source","West")==["r1"]
        split=run(root,tmp,"notes.py",dict(plan,papers=["East","West"],group_by_source_id=True),"split")
        by=rows(split/"comparison.csv")
        assert [r["paper"] for r in by]==["East","West"] and "8 ms" not in by[0]["result"]
        assert "3 ms" not in by[1]["result"]
        report["related_and_separate_papers"]=True
    else:
        report["related_and_separate_papers"]=False
    save(folder/"linear.json",["Methods","Original procedure."])
    work,src=index(root,tmp)
    command(root,"notes.py","outline",work)
    token=next(x["id"] for x in src if x["text"]=="Original procedure.")
    assert load(work/"outline.json")[token]["path"]==["Methods"]
    report["flat_heading_preserved"]=True
    return report

if __name__=="__main__":
    prior=len(sys.argv)==3 and sys.argv[1]=="--baseline"
    with tempfile.TemporaryDirectory() as temp:
        report=probe(Path(sys.argv[2]).resolve() if prior else ROOT,Path(temp))
        print(json.dumps(report,ensure_ascii=False))
        if not prior:
            assert all(report.values()),report
