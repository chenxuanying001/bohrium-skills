"""Rebuild synthetic inputs and inspect the generated deliverables offline."""
import csv, json, sys, tempfile
from pathlib import Path
from copy import deepcopy
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"examples"))
from check_revision import build, index, load, save


def exercise(root,tmp):
    folder=tmp/"inputs"
    folder.mkdir()
    plan=load(root/"examples/plan.json")
    texts=["Trial A uses Laser Scan (LS) on the bench.","Laser Scan measures depth on the bench.",
           "A second reading confirms Laser Scan measures depth on the bench."]
    save(folder/"study.json",{"source_id":"P","paragraphs":[{"paragraph_id":"p"+str(i),"text":t}
                                                               for i,t in enumerate(texts)]})
    work,src=index(root,tmp)
    refs=[next(x["id"] for x in src if x["text"]==t) for t in texts]
    for row,ids in zip(plan["nodes"]+plan["edges"],[[0],[0,1],[1],[0],[1,2]]):
        row["refs"]=[refs[j] for j in ids]
    plan["queries"]=[{"start":"a","depth":2},{"relation":"measures","paragraph_id":"p1","source_id":"P"},
                     {"start":"c","incoming":True,"depth":2,"end":"a"}]
    out,flags=build(root,"graph.py",work,plan,"generated")
    result=[q["result"] for q in load(out/"queries.json")]
    filtered=result[1]["edges"][0]
    with (out/"query_review.csv").open(encoding="utf-8-sig",newline="") as fh:
        rows=list(csv.DictReader(fh))
    reverse=[r for r in rows if r["query"]=="3"]
    return {"full_graph_retained":sorted(len(e["anchors"]) for e in load(out/"graph.json")["edges"])==[1,2],
            "selector_scoped":[r["id"] for r in filtered["anchors"]]==[refs[1]] and
                 [r["paragraph_ids"] for r in rows if r["query"]=="2"]==["p1"],
            "shared_prefix_preserved":len([r for r in rows if r["query"]=="1"])==3,
            "reverse_order":[(r.get("hop"),r.get("walk_from"),r.get("walk_to")) for r in reverse]==
                            [("1","c","b"),("2","b","a")]}

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as t:
        report=exercise(ROOT,Path(t))
        print(json.dumps(report,ensure_ascii=False))
        assert all(report.values()), report
