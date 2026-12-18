"""Deterministic local drafting tests. No remote services or formal task data."""
import csv
import json
from copy import deepcopy
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

TOOL="methods.py"
FILE="methods.md"
EXPANDED="expanded_methods.json"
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
    details=load(complete/"lineage.json")
    assert len(details["generated_passages"])==7 and text.count("## ")==7
    assert "python demo.py --seed 42" in text and "学习率为 0.02" in text
    assert "训练集为 6 条" in text and "测试集为 4 条" in text
    assert "0.01" not in text and details["parameters"]["learning_rate"]["selected"]["value"]=="0.02"
    assert [v["value"] for v in details["parameters"]["learning_rate"]["entries"]]==["0.01","0.02"]
    obj=deepcopy(plan)
    obj["passages"][0]["text"]="按行清除空格，将处理结果保存为新表。"
    _,prose=run("manual_override",obj)
    assert "按行清除空格" in prose and "以原始表格" not in prose
    obj=deepcopy(plan)
    obj["passages"][5]["command"]="python demo.py --seed 11"
    _,prose=run("unverified_command",obj,2)
    assert "--seed 11" not in prose and "command_not_verbatim" in cases["unverified_command"]["flags"]
    obj=deepcopy(plan)
    obj["recorded_run"]["scope"]="Y"
    _,prose=run("wrong_run",obj,2)
    assert "0.02" not in prose and "run_not_unique" in cases["wrong_run"]["flags"]
    obj=deepcopy(plan)
    del obj["passages"][4]["varied"]
    _,prose=run("missing_control",obj,2)
    assert "补充本段" in prose and "missing_composition_fields" in cases["missing_control"]["flags"]
    log=incoming/"record.log.txt"
    old=read(log)
    log.write_text(old.replace("0.02","0.03"),encoding="utf-8")
    index()
    dest,prose=run("new_log",plan)
    assert "0.03" in prose and "0.02" not in prose and "0.03" in read(dest/"parameters.csv")
    log.write_text(old.strip()+" lr=0.06\n",encoding="utf-8")
    index()
    _,prose=run("contradictory_log",plan,2)
    assert "0.06" not in prose and "0.02" not in prose and "log_value_not_unique" in cases["contradictory_log"]["flags"]

    return cases

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(check(Path(tmp)),ensure_ascii=False))
