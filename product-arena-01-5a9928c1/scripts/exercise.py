"""Run the supplied illustrative fixtures in isolation; no evaluation data or network."""
import json, subprocess, sys, tempfile
from pathlib import Path
from folio import load,save
HERE=Path(__file__).resolve().parent
EX=HERE.parent/"examples"

def call(*cmd,expect=0):
    p=subprocess.run([sys.executable,"-B",*map(str,cmd)],capture_output=True,text=True,encoding="utf8",errors="replace",timeout=90)
    if p.returncode!=expect:
        raise AssertionError(str(cmd[:3])+"\n"+p.stderr+"\n"+p.stdout)
    return p.stdout

def put(obj,path,value):
    for part in path[:-1]:
        obj=obj[part]
    obj[path[-1]]=value

def test(folder):
    work,out=folder/"w",folder/"o"
    rules=load(EX/"checks.json")
    tool=HERE/rules["script"]
    call(HERE/"folio.py","index",EX/"input",work)
    for args in rules.get("prepare",[]):
        call(tool,*args,work)
    result=call(tool,work,EX/"plan.json",out)
    initial=load(out/"audit.json")
    assert not initial["errors"] and initial["sources"]
    for f,needles in rules["expect"].items():
        text=(out/f).read_text(encoding="utf-8-sig")
        for needle in needles:
            assert needle in text,(f,needle,text[:240])
    faults=[]
    for n,change in enumerate(rules["faults"]):
        obj=load(EX/"plan.json")
        for patch in change["set"]:
            put(obj,patch[0],patch[1])
        save(work/"mutant.json",obj)
        other=folder/("mutant"+str(n))
        call(tool,work,work/"mutant.json",other,expect=change.get("exit",2))
        bad=load(other/"audit.json")
        codes={x["code"] for x in bad["flags"]}
        assert set(change["detect"])<=codes,(n,change["detect"],codes)
        faults.append(change["detect"])
    case={"case_id":"0007","output_contract":{"type":"object","required":["case_id","rows"],"additionalProperties":False,"properties":{"case_id":{"type":"string"},"rows":{"type":"array","minItems":1,"items":{"type":"object","required":["text"],"properties":{"text":{"type":"string"}}}}}}}
    save(work/"case.json",case)
    save(work/"result.json",{"case_id":"0007","rows":[{"text":"example"}]})
    call(HERE/"folio.py","check",work/"case.json",work/"result.json")
    save(work/"result.json",{"case_id":7,"rows":[{"text":42}],"extra":True})
    call(HERE/"folio.py","check",work/"case.json",work/"result.json",expect=2)
    print(json.dumps({"script":rules["script"],"positive":json.loads(result),"faults_detected":faults,"contract_pair":"pass"},ensure_ascii=False))

if __name__=="__main__":
    if len(sys.argv)>1:
        target=Path(sys.argv[1]);target.mkdir(parents=True,exist_ok=True)
        test(target)
    else:
        with tempfile.TemporaryDirectory() as folder:
            test(Path(folder))
