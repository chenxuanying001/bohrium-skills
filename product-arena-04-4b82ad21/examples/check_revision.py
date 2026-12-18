"""Offline examples. All statements and records are synthetic fixtures."""
import json
import csv
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]/"scripts"

def call(script,*args,allowed=(0,)):
    p=subprocess.run([sys.executable,"-B",str(SCRIPTS/script),*map(str,args)],
                     capture_output=True,timeout=90,encoding="utf-8",errors="replace")
    if p.returncode not in allowed:
        raise AssertionError(f"{script} {p.returncode}\n{p.stderr[-900:]}\n{p.stdout[-300:]}")
    return p.returncode

def put(path,data):
    path.write_text(data if isinstance(data,str) else json.dumps(data,ensure_ascii=False),encoding="utf-8")

def get(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))

def rows(path):
    with path.open(encoding="utf-8-sig",newline="") as stream:
        return list(csv.DictReader(stream))

def probe(directory):
    ip=directory/"input"
    ip.mkdir()
    w=directory/"work"
    put(ip/"A.txt","Lin | Alpha timing | Demo Review | 2022\nIndoor groups recorded at 25 Hz. No exterior sample was included.")
    put(ip/"B.txt","Lin | Beta timing | Demo Review | 2022\nOutdoor groups recorded at 40 Hz. No indoor comparison was included.")
    put(ip/"own.txt","Protocol. Both indoor and outdoor samples at 30 Hz. No superiority claim.")
    call("folio.py","index",ip,w)
    refa={"refs":["S00002"],"basis":"Indoor rate and sampled condition."}
    refb={"refs":["S00004"],"basis":"Outdoor rate and scope."}
    plan={
        "style":"numeric","join":"","order":["background","related","gap","contribution"],
        "must_cite":["A","B"],"required_routes":["室内","室外"],
        "headings":{"background":"研究问题","related":"时间采样","gap":"问题边界","contribution":"本文方案"},
        "works":[{"id":"A","year":2022,"author":"Lin","title":"Alpha timing","venue":"Demo Review","refs":["S00001"]},
                 {"id":"B","year":2022,"author":"Lin","title":"Beta timing","venue":"Demo Review","refs":["S00003"]}],
        "claims":[
            {"id":"A1","role":"related","text":"室内研究采用 25 Hz [@A]，室外研究采用 40 Hz [@B]。","route":"室内",
             "axis":"采样率","setting":"室内组与室外组","limitation":"室内实验没有对应室外样本","support":{"A":refa,"B":refb}},
            {"id":"B1","role":"related","text":"室外观测未同时采集室内样本 [@B]。","route":"室外","axis":"采样率",
             "setting":"室外组","limitation":"无同步室内对照","support":{"B":refb}},
            {"id":"bg","role":"background","text":"室外观测缺少同一套设置下的室内参照 [@B]。","support":{"B":refb}},
            {"id":"g","role":"gap","premises":["A1","B1"],"inference":"场地和采样率同时改变。","boundary":"仅限两份所给记录",
             "text":"在所给记录中，采样率随场地改变，难以单独解释场地差异 [@A][@B]。","support":{"A":refa,"B":refb}},
            {"id":"c","role":"contribution","text":"本文方案将两类场地的采样率固定为 30 Hz。","own":["S00005"],
             "verification":"方案首行","addresses":["g"]}]}
    def render(tag):
        out=directory/tag
        put(w/"draft.json",plan)
        rc=call("argument.py",w,w/"draft.json",out,allowed=(0,2))
        audit=get(out/"audit.json")
        return out,{"exit":rc,"flags":[q["code"] for q in audit["flags"]],"state":audit["state"]}
    facts={}
    clean,normal=render("clean")
    t=(clean/"manuscript.md").read_text(encoding="utf-8")
    normal["first_cite"]=t.split("[",1)[-1].split("]",1)[0]
    normal["section_order"]=get(clean/"claim_map.json")["order"]
    normal["evidence_rows"]=len(rows(clean/"attribution.csv")) if (clean/"attribution.csv").exists() else 0
    normal["chain"]=all(part in (clean/"argument_chain.md").read_text(encoding="utf-8") for part in ["S00002","S00004","S00005","场地和采样率同时改变"]) if (clean/"argument_chain.md").exists() else False
    facts["clean"]=normal
    old=plan["claims"][0]["text"]
    plan["claims"][0]["text"]="室内研究采用 40 Hz [@A]，室外研究采用 25 Hz [@B]。"
    _,facts["swapped"]=render("swapped")
    plan["claims"][0]["text"]=old.replace("25 Hz","25 kHz")
    _,facts["mixed_unit"]=render("mixed_unit")
    plan["claims"][0]["text"]=old
    plan["style"]="author-year"
    yy,facts["collision"]=render("same_year")
    facts["collision"]["distinct"]=all(q in (yy/"sources.md").read_text(encoding="utf-8") and q in (yy/"manuscript.md").read_text(encoding="utf-8") for q in ("2022a","2022b"))
    plan["style"]="latex"
    tex,facts["latex"]=render("tex")
    facts["latex"]["bib"]=bool((tex/"sources.tex").exists() and all(("\\bibitem{"+k+"}") in (tex/"sources.tex").read_text(encoding="utf-8") for k in ("A","B")))
    plan["style"]="numeric"
    gap_text=plan["claims"][3]["text"]
    plan["claims"][3]["text"]="Within these studies, setting and rate varied together [@A; @B]."
    _,facts["cluster"]=render("cluster")
    plan["claims"][3]["text"]=gap_text
    plan["works"][0]["author"]="Li"
    _,facts["truncated_name"]=render("typo")
    return facts

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as target:
        r=probe(Path(target))
    assert r["clean"]["state"]=="checked" and r["clean"]["first_cite"]=="1",r
    assert r["clean"]["section_order"]=={"B":1,"A":2} and r["clean"]["chain"] and r["clean"]["evidence_rows"]==5,r
    assert r["swapped"]["exit"]==2 and r["swapped"]["flags"].count("citation_quantity_mismatch")==2,r
    assert r["mixed_unit"]["state"]=="review" and "verify_citation_unit" in r["mixed_unit"]["flags"],r
    assert r["collision"]["distinct"] and r["collision"]["state"]=="checked",r
    assert r["latex"]["bib"] and r["latex"]["state"]=="checked",r
    assert r["cluster"]["state"]=="checked" and "check_metadata" in r["truncated_name"]["flags"],r
    print(json.dumps(r,ensure_ascii=False))
