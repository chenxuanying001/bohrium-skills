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
    folder.mkdir()
    save(folder/"article.json",{"source_id":"doc","sections":[{"title":"Observations",
        "paragraphs":[{"paragraph_id":"a","text":"The delay was 3 ms. Indoor test."},
                      {"paragraph_id":"b","text":"The delay was 5 ms. Outdoor test."}]}]})
    work,rows=index(root,tmp)
    refs=[r["id"] for r in rows if "delay was" in r["text"]]
    plan={"papers":["article.json"],"fields":["result","limitation"],
          "cards":[{"field":"result","text":f"The delay was {val} ms.","conditions":cond,"refs":[ref]}
                   for val,cond,ref in zip([3,5],["indoor","outdoor"],refs)]}
    plan["cards"].append({"field":"limitation","status":"not_reported","text":"Not stated",
                          "reason":"Inspected both available paragraphs.","paper":"article.json"})
    def test(p,label):
        out,flags=build(root,"notes.py",work,p,label)
        return out,flags,load(out/"cards.json")["cards"]
    out,flags,regular=test(plan,"valid")
    assert not load(out/"audit.json")["errors"]
    _,_,rev=test({**plan,"cards":list(reversed(plan["cards"]))},"reverse")
    ids=lambda cards:{r["text"]:r["id"] for r in cards}
    report={"rows":len(regular),"ids_unchanged":sum(ids(regular)[k]==v for k,v in ids(rev).items()),
            "coverage":load(out/"audit.json")["data"].get("field_states")}
    changed=deepcopy(plan)
    for row in changed["cards"][:2]:
        row["id"]="duplicated"
    _,_,cards=test(changed,"conflicting_id")
    report["duplicate_kept"]=sum(r["id"]=="duplicated" for r in cards)
    changed=deepcopy(plan)
    changed["cards"][-1]["value"]=22
    _,_,cards=test(changed,"no_evidence")
    report["unsupported_value_kept"]=any(r.get("value")==22 for r in cards)
    # Insert a file with the same quote before the intended source; re-index without rewriting the plan.
    stable=deepcopy(plan)
    for r,tag in zip(stable["cards"],["a","b"]):
        r["refs"]=[{"source_id":"doc","paragraph_id":tag,"quote":r["text"]}]
    (folder/"00.txt").write_text("The delay was 3 ms.",encoding="utf8")
    work,rows=index(root,tmp)
    _,_,cards=test(stable,"reindexed")
    report["relocated"]=sum(x["field"]=="result" and x["anchors"][0]["file"]=="article.json" for x in cards)
    # The specified paragraph must agree with the ID even when a sibling ref would be valid.
    first=next(x["id"] for x in rows if x["file"]=="article.json" and "3 ms" in x["text"])
    stable["cards"][0]["refs"][0].update(id=first,paragraph_id="b")
    _,bad,_=test(stable,"contradiction")
    report["conflicting_selector_rejected"]="locator_not_found" in bad
    return report


def check():
    with tempfile.TemporaryDirectory() as t:
        report=experiment(ROOT,Path(t))
        assert report["ids_unchanged"]==report["rows"]==3,report
        assert report["coverage"]=={"evidenced":1,"unresolved":1}
        assert not report["duplicate_kept"] and not report["unsupported_value_kept"]
        assert report["relocated"]==2 and report["conflicting_selector_rejected"]
        assert command(ROOT,"locators.py",Path(t)/"work")==0
        assert (Path(t)/"work/locators.jsonl").stat().st_size>0
        print(json.dumps(report,ensure_ascii=False))


if __name__=="__main__":
    check()
