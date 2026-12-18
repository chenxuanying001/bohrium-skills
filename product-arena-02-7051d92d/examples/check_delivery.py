"""Test structured delivery in a temporary directory. No input or answer files required."""
import sys,io,tempfile,contextlib,json
from pathlib import Path
def check(root,strict=True):
    from folio import save,load,sha,inventory,Audit
    import deliver
    inp=root/"in";w=root/"wk";out=root/"artifacts";plan=w/"plan.json";draft=w/"draft.json"
    save(inp/"document.txt","Test evidence.")
    with contextlib.redirect_stdout(io.StringIO()):
        inventory(inp,w);save(plan,{})
        a=Audit(w,plan,out);a.pins("statement","S00001")
        save(out/"body.md","Two matched items.")
        save(out/"cards.json",{"cards":[{"k":"a"},{"k":"b"}],"coverage":{"n":2}})
        a.done({},["body.md","cards.json"])
    cp=inp/"case.json"
    answer={"type":"object","additionalProperties":False,"required":["text"],"properties":{"text":{"type":"string"}}}
    schema={"type":"object","additionalProperties":False,"properties":{"case_id":{"type":"string"},"status":{"type":"string"},"answer":answer,"cards":{"type":"object","properties":{"coverage":{"type":"object"}}}},"required":["case_id","status","answer","cards"]}
    c={"case_id":"007","output_contract":schema}
    save(cp,c)
    d=deliver.propose(c,out)
    results={"filled":d.get("answer",{}).get("text","").strip()=="Two matched items.","object":d.get("cards",{}).get("coverage")=={"n":2}}
    d.update(answer={"text":"Reviewed text"},cards={"coverage":{"n":2}},status="completed")
    save(draft,d)
    def final(*extra):
        prior=sys.argv
        try:
            sys.argv=['deliver.py','final',str(cp),str(out),str(draft),*map(str,extra)]
            with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
                return deliver.main()
        finally:
            sys.argv=prior
    assert final()==0
    target=out/"result.json";h=target.read_bytes()
    save(draft,dict(d,answer={"text":"  "}))
    results["blank_rejected"]=final()==2 and target.read_bytes()==h
    save(draft,d)
    save(out/"body.md","Two matched items, reviewed.")
    results["change_detected"]=final()==2
    if strict:
        assert target.read_bytes()==h
        stamp=w/"approval.json";save(stamp,{"body.md":{"sha256":sha((out/"body.md").read_bytes()),"reason":"Reviewed word choice."}})
        assert final("--reviewed",stamp)==0 and load(out/"reviewed_changes.json")[0]["file"]=="body.md"
    save(draft,dict(d,case_id=7));results["type_preserved"]=final()==2
    schema["properties"]["cards"]={"type":"array"}
    results["array"]=len(deliver.propose(c,out)["cards"])==2
    schema["$defs"]={"result":answer}
    schema["properties"]["answer"]={"$ref":"#/$defs/result"}
    results["local_ref"]=(deliver.propose(c,out).get("answer") or {}).get("text","").startswith("Two matched")
    save(w/"sources.jsonl",(w/"sources.jsonl").read_text(encoding="utf8").replace("Test evidence","Other evidence"))
    results["index_change"]=any(x["code"]=="source_index_changed" for x in Audit(w,plan,out).issues)
    print(json.dumps(results))
    if strict:assert all(results.values()),results
if __name__=="__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(tmp))
