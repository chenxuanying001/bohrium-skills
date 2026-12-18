"""Synthetic offline exercise. Build isolated inputs and reopen the actual artifacts."""
import csv, json, sys, tempfile, subprocess
from pathlib import Path
from copy import deepcopy

ROOT=Path(__file__).resolve().parents[1]


def save(path,obj):
    path.write_text(json.dumps(obj,ensure_ascii=False,indent=2),encoding="utf-8")


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def command(root,script,*args):
    result=subprocess.run([sys.executable,"-B",str(root/"scripts"/script),*map(str,args)],
                          text=True,encoding="utf-8",errors="replace",capture_output=True,timeout=60)
    if result.returncode not in (0,2) or result.stderr.strip():
        raise AssertionError((script,result.returncode,result.stderr[:350]))
    return result.returncode


def build(root,script,work,plan,label):
    out=work.parent/label
    save(work/"draft.json",plan)
    status=command(root,script,work,work/"draft.json",out)
    audit=load(out/"audit.json")
    assert (status==2)==bool(audit["errors"])
    return out,sorted({f["code"] for f in audit["flags"]})


def index(root,tmp):
    work=tmp/"work"
    assert command(root,"folio.py","index",tmp/"inputs",work)==0
    rows=[json.loads(s) for s in (work/"sources.jsonl").read_text(encoding="utf8").splitlines()]
    return work,rows


def exercise(root,tmp):
    folder=tmp/"inputs"
    folder.mkdir()
    tree={"sections":[{"subsections":[{"paragraphs":[
        {"paragraph_id":"J1","text":"After calibration, response time fell by 2 ms."}],
        "title":"Bench measurements"}],"title":"Evidence"},
        {"title":"Limitations","paragraphs":[{"paragraph_id":"J2","text":"Only indoor conditions were studied."}]}]}
    save(folder/"lab.json",tree)
    (folder/"second.txt").write_text("An unrelated study measured a delay of 9 ms.",encoding="utf8")
    work,rows=index(root,tmp)
    pick=lambda part:next(x["id"] for x in rows if part in x["text"])
    r,l,other=pick("response"),pick("Only indoor"),pick("unrelated")
    plan={"papers":["lab.json"],"fields":["result","limitation","data"],
          "aliases":{"latency":["response time","时延"]},
          "cards":[{"id":"R","field":"result","metric":"latency","value":2,"unit":"ms","tags":["response time"],
                    "conditions":"after calibration","text":"Response time fell by 2 ms.","refs":[r],"links":["L"]},
                   {"id":"L","field":"limitation","text":"Only indoor conditions were studied.","refs":[l]},
                   {"id":"D","field":"data","paper":"lab.json","status":"not_reported",
                    "text":"Sample count is unspecified.","reason":"No sample count in the supplied sections."}]}
    out,flags=build(root,"notes.py",work,plan,"ok")
    cards=load(out/"cards.json")
    comparison=(out/"comparison.csv").read_text(encoding="utf-8-sig")
    result={"field_count":len(cards["coverage"]["lab.json"]),"flags":flags,
            "section_paths":[x["path"] for x in cards["cards"][:2]],
            "has_condition":"after calibration" in comparison,
            "has_unreported_flag":"not_reported" in comparison,
            "has_provenance":"R" in comparison and r in comparison}
    for name in ("mixed_papers","wrong_unit","missing_link"):
        fault=deepcopy(plan)
        card=fault["cards"][0]
        if name=="mixed_papers":
            card.update(text="Response time fell by 9 ms.",value=9,refs=[r,other])
        elif name=="wrong_unit":
            card.update(text="Response time fell by 2 s.",unit="s")
        else:
            card["links"]=["absent"]
        changed,issues=build(root,"notes.py",work,fault,name)
        result[name]={"errors":[f["code"] for f in load(changed/"audit.json")["flags"] if f["level"]=="error"],
                      "published_results":sum(c["field"]=="result" for c in load(changed/"cards.json")["cards"])}
    return result


def check():
    with tempfile.TemporaryDirectory() as folder:
        tmp=Path(folder)
        report=exercise(ROOT,tmp)
        assert not load(tmp/"ok/audit.json")["errors"]
        assert report["section_paths"]==[["Evidence","Bench measurements"],["Limitations"]]
        assert report["has_condition"] and report["has_unreported_flag"] and report["has_provenance"]
        assert "cross_paper_evidence" in report["mixed_papers"]["errors"]
        assert "value_unit_mismatch" in report["wrong_unit"]["errors"]
        assert "invalid_card_link" in report["missing_link"]["errors"]
        assert not report["mixed_papers"]["published_results"] and not report["wrong_unit"]["published_results"]
        assert load(tmp/"ok/cards.json")["field_status"]["lab.json"]["data"]==[{"id":"D","status":"not_reported"}]
        query=[sys.executable,"-B",str(ROOT/"scripts/notes.py"),"query",str(tmp/"ok/cards.json")]
        hits=subprocess.check_output(query+["时延"],encoding="utf8").splitlines()
        assert len(hits)==1 and json.loads(hits[0])["links"]==["L"]
        assert not subprocess.check_output(query+["source_sha256"]).strip()
        with (tmp/"ok/evidence.csv").open(encoding="utf-8-sig",newline="") as table:
            assert len(list(csv.DictReader(table)))==2
        print(json.dumps(report,ensure_ascii=False))


if __name__=="__main__":
    check()
