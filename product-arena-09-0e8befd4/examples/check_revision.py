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


def make_case():
    # Same texts and paragraph indexes in two distinct, explicitly attributed reports.
    return {"reports":[{"source_id":key,"citation":"Timing "+key+" | Example Team | 2025 | v1",
                         "paragraphs":[{"paragraph_id":"p"+str(i),
                            "text":f"Method A was {i+2} ms {op} than Method B on trial {i}."}
                            for i in range(1,11) for op in ["higher" if i%2 else "lower"]]}
                        for key in ("north","south")]}


def exercise(root,tmp):
    folder=tmp/"inputs"
    folder.mkdir()
    source=make_case()
    save(folder/"collection.json",source)
    work,rows=index(root,tmp)
    ids={x["loc"]["pointer"]:x["id"] for x in rows}
    papers={}
    claims=[]
    for j,report in enumerate(source["reports"]):
        k=report["source_id"]
        pos=f"/reports/{j}/"
        papers[k]={"source_id":k,"file":"collection.json","title":"Timing "+k,
                   "authors":["Example Team"],"year":2025,"version":"v1","refs":[ids[pos+"citation"]]}
        for i,e in enumerate(report["paragraphs"],1):
            claims.append({"id":f"{k}-{i}","paper":k,"subject":"Method A","object":"Method B",
                           "predicate":"higher_than" if i%2 else "lower_than","condition":f"trial {i}",
                           "condition_mention":f"trial {i}","text":e["text"],"value":i+2,"unit":"ms",
                           "polarity":"positive","support":"direct","modality":"observed","confidence":"high",
                           "basis":"Both devices, condition, sign and difference appear in the same observation.",
                           "refs":[ids[pos+f"paragraphs/{i-1}/text"]]})
    plan={"papers":papers,"claims":claims}
    out,flags=build(root,"nanopub.py",work,plan,"ok")
    data=load(out/"claims.json")
    result={"input":len(claims),"emitted":len(data["claims"]),"flags":flags,
            "named_graphs":load(out/"audit.json")["data"]["graphs"]}
    fault=deepcopy(plan)
    extras=[]
    for label,patch in [
        ("direction",{"predicate":"lower_than"}),
        ("subject",{"subject":"Method B","object":"Method A"}),
        ("unit",{"unit":"s"}),
        ("paper",{"refs":claims[10]["refs"]}),
        ("condition",{"condition":"trial X","condition_mention":"trial X"})]:
        extras.append({**claims[0],**patch,"id":label})
    fault["claims"].extend(extras)
    changed,issues=build(root,"nanopub.py",work,fault,"perturbed")
    result["held"]=load(changed/"claims.json")["withheld"]
    result["fault_codes"]=issues
    return result


def check():
    with tempfile.TemporaryDirectory() as folder:
        tmp=Path(folder)
        report=exercise(ROOT,tmp)
        assert report["emitted"]==20 and report["named_graphs"]==80 and not report["flags"],report
        assert set(report["held"])=={"direction","subject","unit","paper","condition"},report
        assert {"opposite_comparison","value_unit_mismatch","mixed_paper_evidence","unlinked_condition"}<=set(report["fault_codes"])
        claims=load(tmp/"ok/claims.json")["claims"]
        assert len({c["uid"] for c in claims})==20
        assert all(c["anchors"][0]["source_id"]==c["paper"] for c in claims)
        assert command(ROOT,"nanopub.py","candidates",tmp/"work")==0
        rows={r["id"]:r["text"] for r in map(json.loads,(tmp/"work/sources.jsonl").read_text(encoding="utf8").splitlines())}
        for hint in map(json.loads,(tmp/"work/selectors.jsonl").read_text(encoding="utf8").splitlines()):
            ref=hint["ref"]
            assert rows[ref["id"]][ref["start"]:ref["start"]+len(ref["quote"])]==ref["quote"]
        with (tmp/"ok/selectors.csv").open(encoding="utf-8-sig",newline="") as f:
            assert len(list(csv.DictReader(f)))==40
        print(json.dumps(report,ensure_ascii=False))


if __name__=="__main__":
    check()
