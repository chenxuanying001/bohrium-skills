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
    from copy import deepcopy
    ip=directory/"input"
    w=directory/"work"
    ip.mkdir()
    put(ip/"run.log.txt","run=Q batch_size=32 seed=7 lr=1e-3 timeout=4 ms")
    put(ip/"sample.txt","Demo v2 contains train=3 test=2 total=5.\nTrain IDs s1 s2 s3. Test IDs s4 s5.\nGroup IDs a a b c d.")
    call("folio.py","index",ip,w)
    call("methods.py","scan",w)
    def make(name,value,unit=""):
        return {"key":name,"observations":[{"scope":"Q","kind":"log","source":"S00001","value":value,"unit":unit}],"use":0}
    plan={
        "parameters":[make("batch_size",32),make("seed",7),make("lr","1e-3"),make("timeout",4,"ms")],
        "required_sections":["parameters","dataset"],
        "required_parameters":["batch_size","seed","learning_rate","timeout"],
        "passages":[{"id":"p","section":"parameters","text":"Run Q used batch size 32, seed 7, lr 1e-3 and timeout 4 ms.",
                     "parameters":["bs","seed","lr","timeout"],"scope":"Q"},
                    {"id":"d","section":"dataset","text":"Demo v2 used 3 training and 2 test samples.","refs":["S00002"]}],
        "splits":[{"dataset":"Demo","version":"v2","parts":{"train":3,"test":2},"total":5,
                   "refs":["S00002","S00003","S00004"],
                   "ids":{"train":["s1","s2","s3"],"test":["s4","s5"]},
                   "group_ids":{"train":["a","a","b"],"test":["c","d"]}}]}
    facts={}
    def run(tag,obj):
        put(w/"plan.json",obj)
        out=directory/tag
        status=call("methods.py",w,w/"plan.json",out,allowed=(0,2))
        audit=get(out/"audit.json")
        facts[tag]={"exit":status,"state":audit["state"],"flags":[q["code"] for q in audit["flags"]]}
        return out
    clean=run("clean",plan)
    scan=get(w/"parameters.json")["candidates"]
    facts["clean"]["seed_kind"]=next(o["kind"] for o in scan if o["key"]=="seed")
    facts["clean"]["rows"]=len(rows(clean/"parameters.csv"))
    facts["clean"]["replication"]=(clean/"replication.md").exists()
    # Same two numbers, attached to the wrong names in prose.
    swapped=deepcopy(plan)
    swapped["passages"][0]["text"]="Run Q used batch size 7, seed 32, lr 1e-3 and timeout 4 ms."
    run("prose_swapped",swapped)
    # Now both table and prose agree, but contradict the single shared source line.
    swapped["parameters"][0]["observations"][0]["value"]=7
    swapped["parameters"][1]["observations"][0]["value"]=32
    run("source_swapped",swapped)
    obj=deepcopy(plan)
    obj["passages"][0]["text"]="Run Q used batch size 32, seed 7, lr 0.001 and timeout 4 ms."
    run("decimal",obj)
    obj=deepcopy(plan)
    obj["passages"][0]["text"]="批大小为32，随机种子为7，学习率为0.001，timeout 4ms。"
    run("chinese",obj)
    obj=deepcopy(plan)
    obj["passages"][0]["text"]="Run Q used batch size 32, seed 7, lr 1e-3 and timeout 4 s."
    run("seconds",obj)
    obj=deepcopy(plan)
    obj["passages"][1]["text"]="Demo v2 used 2 training and 3 test samples."
    run("split_prose",obj)
    obj["splits"][0].update(parts={"train":2,"test":3},ids={"train":["s1","s2"],"test":["s3","s4","s5"]},
                            group_ids={"train":["a","a"],"test":["b","c","d"]})
    run("split_source",obj)
    obj=deepcopy(plan)
    obj["splits"][0]["group_ids"]["test"][0]="b"
    run("shared_group",obj)
    obj=deepcopy(plan)
    obj["splits"][0].pop("ids")
    obj["splits"][0].pop("group_ids")
    out=run("unverified",obj)
    facts["unverified"]["question"]=bool((out/"confirm.md").read_text(encoding="utf-8").strip())
    obj=deepcopy(plan)
    obj["parameters"][1]["observations"][0]["scope"]="P"
    obj["passages"][0].pop("scope")
    run("run_switched",obj)
    return facts

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as target:
        r=probe(Path(target))
    assert r["clean"]["state"]=="checked" and r["clean"]["seed_kind"]=="log" and r["clean"]["rows"]==4 and r["clean"]["replication"],r
    for name in ("decimal","chinese"):
        assert r[name]["state"]=="checked",r[name]
    for name,expected,n in [
        ("prose_swapped","passage_key_mismatch",2),
        ("source_swapped","observation_key_mismatch",2),
        ("seconds","parameter_unit_mismatch",1),
        ("split_prose","passage_split_mismatch",2),
        ("split_source","source_split_mismatch",2),
        ("shared_group","group_leakage",1),
        ("run_switched","observation_run_mismatch",1)]:
        assert r[name]["exit"]==2 and r[name]["flags"].count(expected)==n,(name,r[name])
    assert r["unverified"]["state"]=="review" and r["unverified"]["question"],r
    print(json.dumps(r,ensure_ascii=False))
