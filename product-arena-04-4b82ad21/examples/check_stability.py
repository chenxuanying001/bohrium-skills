"""Deterministic local drafting tests. No remote services or formal task data."""
import csv
import json
from copy import deepcopy
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

TOOL="argument.py"
FILE="manuscript.md"
EXPANDED="expanded_argument.json"
HERE=Path(__file__).resolve().parent
SCRIPTS=HERE.parent/"scripts"

def read(p):
    return p.read_text(encoding="utf-8-sig")

def load(p):
    return json.loads(read(p))

def invoke(tool,*args,expected=0):
    r=subprocess.run([sys.executable,"-B",SCRIPTS/tool,*args],capture_output=True,
                     encoding="utf-8",errors="replace",timeout=90)
    if r.returncode!=expected:
        raise AssertionError((tool,expected,r.returncode,r.stdout[-350:],r.stderr[-400:]))

def check(tmp):
    incoming=tmp/"input"
    shutil.copytree(HERE/"input",incoming)
    work=tmp/"work"
    def index():
        invoke("folio.py","index",incoming,work)
    index()
    cases={}
    plan=load(HERE/"compose.json")
    def run(label,src,rc=0):
        output=tmp/label
        draft=work/"draft.json"
        draft.write_text(json.dumps(src,ensure_ascii=False),encoding="utf-8")
        invoke(TOOL,work,draft,output,expected=rc)
        audit=load(output/"audit.json")
        assert all((output/n).is_file() for n in audit["files"])
        cases[label]={"state":audit["state"],"flags":[q["code"] for q in audit["flags"]]}
        return output,read(output/FILE)
    complete,text=run("complete",plan)
    assert cases["complete"]["state"]=="checked",cases
    expanded=load(work/EXPANDED)
    _,kept=run("replay",expanded)
    assert text==kept and cases["replay"]["state"]=="checked",cases
    _,repeat=run("repeat",plan)
    assert repeat==text,cases
    matrix=load(complete/"claim_map.json")["comparisons"][0]
    assert matrix["buckets"]["different"]==["场地","采样率"]
    assert tuple(matrix["works"])==("A","B")
    assert all(s in text for s in ["10 Hz","5 Hz","所给的两项研究","不能据此","本文拟","[1]","[2]"])
    with (complete/"conditions.csv").open(encoding="utf-8-sig",newline="") as f:
        cells=list(csv.DictReader(f))
    assert len(cells)==4 and cells[1]["work"]=="B" and cells[3]["value"]=="5 Hz"
    obj=deepcopy(plan)
    obj["comparisons"][0]["studies"][0]["conditions"]["采样率"]="5 Hz"
    run("misattribution",obj,2)
    assert "unlinked_number" in cases["misattribution"]["flags"],cases
    obj=deepcopy(plan)
    del obj["comparisons"][0]["response"]["own"]
    _,prose=run("no_own_evidence",obj,2)
    assert "本文拟" not in prose and "response_needs_status_and_own_material" in cases["no_own_evidence"]["flags"]
    obj=deepcopy(plan)
    obj["comparisons"][0]["studies"].reverse()
    main,prose=run("switched_order",obj)
    assert load(main/"claim_map.json")["order"]=={"B":1,"A":2}
    assert "室外以 5 Hz" in prose and "室内以 10 Hz" in prose
    obj=deepcopy(plan)
    obj["comparisons"][0]["studies"][1]["conditions"]["采样率"]=None
    main,prose=run("missing_condition",obj)
    assert "不能据此" not in prose and "factor_unreported" in cases["missing_condition"]["flags"]
    assert load(main/"claim_map.json")["comparisons"][0]["buckets"]["missing"]==["采样率"]
    obj=deepcopy(plan)
    (incoming/"b.txt").write_text(read(incoming/"b.txt").replace("5 Hz","10 Hz"),encoding="utf-8")
    index()
    obj["comparisons"][0]["studies"][1]["conditions"]["采样率"]="10 Hz"
    dest,prose=run("same_rate",obj)
    comparison=load(dest/"claim_map.json")["comparisons"][0]
    assert comparison["buckets"]["same"]==["采样率"] and "采样率相同" in prose
    assert "两项条件同时改变" not in prose and "revisit_reasoning_after_change" in cases["same_rate"]["flags"],cases
    (incoming/"b.txt").write_text(read(incoming/"b.txt").replace("10 Hz","10.0 Hz"),encoding="utf-8")
    index()
    obj["comparisons"][0]["studies"][1]["conditions"]["采样率"]="10.0 Hz"
    dest,prose=run("decimal_rate",obj)
    assert "两项条件同时改变" not in prose and "采样率相同" in prose

    return cases

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(check(Path(tmp)),ensure_ascii=False))
