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
    plan=load(root/"examples/plan.json")
    # p1 gives the name, p2 gives the variable. Neither alone states the relation.
    lines=["Trial A uses Laser Scan (LS) on the bench.","Laser Scan has a single target metric.",
           "It measures depth on the bench."]
    def prepare():
        save(folder/"study.json",{"source_id":"P","paragraphs":[
          {"paragraph_id":"p"+str(i),"text":t} for i,t in enumerate(lines)]})
        work,src=index(root,tmp)
        return [next(x["id"] for x in src if x["text"]==t) for t in lines]
    refs=prepare()
    for obj,ids in zip(plan["nodes"]+plan["edges"],[[0],[0,1],[2],[0],[1,2]]):
        obj["refs"]=[refs[i] for i in ids]
    plan["queries"]=[{"start":"a","depth":2},{"start":"c","incoming":True,"depth":2,"end":"a"},
        {"source_id":"P","paragraph_id":"p1","relation":"measures"},
        {"source_id":"P","paragraph_id":"p2","relation":"measures"},
        {"start":"LS","source_id":"P","paragraph_id":"p2"},
        {"source_id":"P","paragraph_id":"missing"}]
    out=run(root,tmp,"graph.py",plan,"first")
    graph=load(out/"graph.json")
    results=[x["result"] for x in load(out/"queries.json")]
    review=rows(out/"query_review.csv")
    for e in graph["edges"]:
        assert "selection" not in e
    assert len(graph["edges"])==2 and results[-1]["state"]=="no_supported_path"
    assert results[1]["paths"][0]["path"]==["c","b","a"]
    assert all((q["edges"][0]["id"]==results[4]["paths"][0]["edges"][0]["id"]) for q in results[2:4])
    assert len([r for r in review if r["query"]=="1"])==2
    counts=[]
    for ix,r in enumerate(results[2:5]):
        j=int(ix>0)
        e=(r.get("edges") or r["paths"][0]["edges"])[0]
        sel=e.get("selection",{})
        counts.append([p["quote"] for p in e["anchors"]]==lines[1:] and sel.get("matched")==[j]
            and sel.get("context")==[1-j] and sel.get("standalone_support")=="not_assessed"
            and r.get("context_required")==[e["id"]])
    shared=next(x for x in review if x["query"]=="1" and x["source"]=="a")
    reverse=sorted((v["hop"],v["from"],v["to"]) for x in review if x["query"]=="2"
                   for v in json.loads(x.get("walks_json") or "[]"))
    scoped=next(x for x in review if x["query"]=="3")
    # Extend the corpus, then repeat a reference and add opposite evidence.
    lines.append("Laser Scan does not measure depth on the bench.")
    refs=prepare()
    plan["edges"].extend([deepcopy(plan["edges"][1]),dict(plan["edges"][1],polarity="negative",
         basis="The new passage explicitly denies measurement.",refs=[refs[3]])])
    later=run(root,tmp,"graph.py",plan,"extended")
    g=load(later/"graph.json")
    assert len(g["edges"])==3 and len(g["conflicts"])==1
    assert {e["id"] for e in graph["edges"]}<{e["id"] for e in g["edges"]}
    return {"unfiltered_graph_and_reverse_ok":True,"stable_ids_dedup_conflict":True,
      "complete_groups_with_distinct_hits":sum(counts)==3,
      "csv_separates_hit_and_context":scoped.get("matched_ids")==refs[1] and scoped.get("context_ids")==refs[2],
      "shared_edge_one_row_two_visits":len(json.loads(shared.get("walks_json") or "[]"))==2,
      "incoming_walk_preserved":reverse==[(1,"c","b"),(2,"b","a")]}

if __name__=="__main__":
    prior=len(sys.argv)==3 and sys.argv[1]=="--baseline"
    with tempfile.TemporaryDirectory() as temp:
        report=probe(Path(sys.argv[2]).resolve() if prior else ROOT,Path(temp))
        print(json.dumps(report,ensure_ascii=False))
        if not prior:
            assert all(report.values()),report
