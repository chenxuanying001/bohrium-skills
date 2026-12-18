"""Offline stability checks on generated materials, with no private or formal case data."""
import sys, csv, json, shutil, tempfile
from pathlib import Path
from copy import deepcopy
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
from check_revision import save, load, command, index, build
ROOT=HERE.parent


def experiment(root,tmp):
    folder=tmp/"inputs"
    shutil.copytree(root/"examples/input",folder)
    work,rows=index(root,tmp)
    plan=load(root/"examples/plan.json")
    only={"question":"Which named trial uses Laser Scan?","start":"LS","incoming":True,"relation":"uses"}
    plan["queries"]=[only]
    def test(p,label):
        out,flags=build(root,"graph.py",work,p,label)
        return out,flags,load(out/"queries.json")
    out,flags,answers=test(plan,"one_request")
    report={"user_query_preserved":answers[0]["query"]==only,
            "user_path":answers[0]["result"]["paths"][0]["path"],
            "queries_executed":len(answers),
            "verified_edge_hits":sum(bool(q["result"].get("edges") or q["result"].get("paths")) for q in answers)}
    reverse=deepcopy(plan)
    reverse["edges"].reverse()
    reverse["nodes"].reverse()
    _,_,replayed=test(reverse,"permuted")
    report["same_questions"]=[item["query"] for item in replayed]==[item["query"] for item in answers]
    strict={**plan,"suggest_queries":False}
    _,issues,raw=test(strict,"no_support_questions")
    report["manual_only_preserved"]="insufficient_queries" in issues and len(raw)==1
    named=deepcopy(plan)
    named["queries"]=[only,{"relation":"uses"},{"relation":"measures"}]
    loc={row["id"]:{"file":row["file"],"quote":row["text"]} for row in rows}
    for x in named["nodes"]+named["edges"]:
        x["refs"]=[deepcopy(loc[s]) for s in x["refs"]]
    (folder/"00.txt").write_text(rows[0]["text"],encoding="utf8")
    work,rows=index(root,tmp)
    fixed,_,_=test(named,"moved")
    report["relocated_edges"]=len(load(fixed/"graph.json")["edges"])
    ambiguous=deepcopy(named)
    for r in ambiguous["nodes"][0]["refs"]:
        del r["file"]
        r["line"]=1
    _,issues,_=test(ambiguous,"ambiguous")
    report["ambiguous_rejected"]="ambiguous_locator" in issues
    return report


def check():
    with tempfile.TemporaryDirectory() as t:
        report=experiment(ROOT,Path(t))
        assert report["queries_executed"]==report["verified_edge_hits"]==3,report
        assert report["user_query_preserved"] and report["user_path"]==["b","a"]
        assert report["same_questions"] and report["manual_only_preserved"]
        assert report["relocated_edges"]==2 and report["ambiguous_rejected"]
        with (Path(t)/"one_request/query_review.csv").open(encoding="utf-8-sig",newline="") as fh:
            rows=list(csv.DictReader(fh))
            assert {r["query"] for r in rows}=={"1","2","3"} and all(r["evidence_ids"] for r in rows)
            assert {r["purpose"] for r in rows}=={"requested","supplementary_graph_check"}
        print(json.dumps(report,ensure_ascii=False))


if __name__=="__main__":
    check()
