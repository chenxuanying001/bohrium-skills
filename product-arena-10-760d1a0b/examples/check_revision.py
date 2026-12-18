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
    corpus={"doi":"first-document-only","paragraphs":[
        {"text":"At bench, Laser Scan (LS) reports depth.","source_id":"A","paragraph_id":"p1"},
        {"text":"At bench, Laser Scan (LS) reports depth.","source_id":"B","paragraph_id":"p1"},
        {"text":"Sample X uses Laser Scan in the west.","source_id":"A","paragraph_id":"p2"},
        {"text":"Sample X uses Laser Scan in the east.","source_id":"B","paragraph_id":"p2"},
        {"text":"We used RMS for calibration.","source_id":"B","paragraph_id":"p3"}]}
    save(folder/"combined.json",corpus)
    work,rows=index(root,tmp)
    a,b,c,d,e=[r["id"] for r in rows if r["loc"]["pointer"].endswith("/text")]
    def edge(left,rel,right,refs,where):
        return {"source":left,"relation":rel,"target":right,"support":"direct",
                "polarity":"positive","condition":where,"refs":refs,"basis":"Named in the supplied laboratory sentence."}
    plan={"required_sources":["A","B"],
          "relations":{"reports":{"from":"Method","to":"Metric"},"uses":{"from":"Sample","to":"Method"}},
          "nodes":[{"id":"scan","label":"Laser Scan","type":"Method","scope":"concept","aliases":["LS"],
                    "merge_basis":"Identical instrument family, abbreviation and measured quantity. No claim of shared devices.","refs":[a,b]},
                   {"id":"z","label":"depth","type":"Metric","refs":[a,b],"merge_basis":"Same metric name and method. No pooling of values."},
                   {"id":"west","label":"Sample X","type":"Sample","scope":"instance","refs":[c]},
                   {"id":"east","label":"Sample X","type":"Sample","scope":"instance","refs":[d]}],
          "separations":[{"nodes":["west","east"],"reason":"Unrelated local sample names in different locations."}],
          "edges":[edge("scan","reports","z",[a],"bench"),edge("scan","reports","z",[b],"bench"),
                   edge("west","uses","scan",[c],"west"),edge("east","uses","scan",[d],"east")],
          "queries":[{"source_id":"A","relation":"reports"},{"start":"Sample X","source_id":"B"},
                     {"start":"LS","end":"depth","source_id":"B"},{"start":"Sample X"}]}
    out,flags=build(root,"graph.py",work,plan,"ok")
    g=load(out/"graph.json")
    queries=[x["result"] for x in load(out/"queries.json")]
    result={"edges":len(g["edges"]),"flags":flags,
            "scoped_resolution":queries[1]["state"],"unscoped_resolution":queries[3]["state"],
            "qualified_anchors":sum(1 for x in g["nodes"]+g["edges"] for pin in x["anchors"]
                                    if pin.get("source_id") and pin.get("paragraph_id")),
            "filtered_identities":[e.get("source_ids") for e in queries[0].get("edges",[])],
            "scoped_paths":len(queries[1].get("paths",[]))}
    for name in ("cross_paper","wrong_instance","partial_name","undocumented_merge","bad_filter"):
        fault=deepcopy(plan)
        if name=="cross_paper":
            fault["edges"].append(edge("west","uses","scan",[c,b],"west"))
        elif name=="wrong_instance":
            fault["edges"].append(edge("west","uses","scan",[d],"east"))
        elif name=="partial_name":
            fault["nodes"].append({"id":"noise","type":"Method","label":"MS","refs":[e]})
        elif name=="undocumented_merge":
            del fault["nodes"][1]["merge_basis"]
        else:
            fault["queries"][0]["wrong_filter"]="A"
        changed,issues=build(root,"graph.py",work,fault,name)
        result[name]=[x["code"] for x in load(changed/"audit.json")["flags"] if x["level"]=="error"]
    return result


def check():
    with tempfile.TemporaryDirectory() as folder:
        tmp=Path(folder)
        report=exercise(ROOT,tmp)
        assert report["edges"]==4 and report["qualified_anchors"]==10,report
        assert report["scoped_resolution"]=="found" and report["unscoped_resolution"]=="ambiguous_or_unknown"
        assert report["filtered_identities"]==[["A"]]
        assert "cross_paper_direct_edge" in report["cross_paper"]
        assert "wrong_instance_for_paper" in report["wrong_instance"]
        assert "unattested_name" in report["partial_name"]
        assert "cross_paper_merge_needs_basis" in report["undocumented_merge"]
        assert "invalid_query_filter" in report["bad_filter"]
        assert command(ROOT,"graph.py","catalog",tmp/"work")==0
        assert len((tmp/"work/paragraphs.jsonl").read_text(encoding="utf8").splitlines())==5
        graph=load(tmp/"ok/graph.json")
        assert not load(tmp/"ok/audit.json")["errors"]
        assert all("doi" not in pin for row in graph["nodes"] for pin in row["anchors"])
        assert len(graph["paper_coverage"]["B"]["edges"])==2
        assert len(graph["alignment_decisions"])>=3
        assert load(tmp/"ok/queries.json")[1]["result"]["paths"][0]["path"]==["east","scan"]
        with (tmp/"ok/evidence.csv").open(encoding="utf-8-sig",newline="") as inp:
            assert len(list(csv.DictReader(inp)))==10
        print(json.dumps(report,ensure_ascii=False))


if __name__=="__main__":
    check()
