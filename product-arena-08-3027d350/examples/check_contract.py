"""Independent local CLI regression for field-level PDF evidence. Standard library only."""
from pathlib import Path
import json,subprocess,sys,tempfile,zlib,struct

TOOLS=Path(__file__).resolve().parents[1]/"scripts"
def save(path,data):
    path.write_text(json.dumps(data,ensure_ascii=False),encoding="utf-8-sig")
def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))
def png(color):
    def chunk(tag,body):
        return struct.pack(">I",len(body))+tag+body+struct.pack(">I",zlib.crc32(tag+body))
    return (b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",1,1,8,0,0,0,0))
            +chunk(b"IDAT",zlib.compress(bytes([0,color])))+chunk(b"IEND",b""))
def closed(fields):
    return {"type":"object","properties":fields,"required":list(fields),"additionalProperties":False}

def check(folder):
    out=folder/"校验 output";w=folder/"原始 记录"
    (w/"crops").mkdir(parents=True)
    case=folder/"问题 Case.json"; result=out/"result.json"; proof=out/"field_provenance.json"
    index=w/"evidence.jsonl";patch=w/"实测 补丁.json"
    attributes={"count":{"type":"integer"},"flag":{"type":"boolean"},"unit":{"type":"string"}}
    data={"case_id":"007","output_contract":closed({"case_id":{"type":"string"},"status":{"type":"string","enum":["success","partial"]},"answer":closed(attributes)})}
    save(case,data)
    source=w/"crops"/"表格 1.png"; source.write_bytes(png(128))
    published=out/"previews"/source.name
    records=[
        {"evidence_id":"d1_p1_a","excerpt":"count 0","crop_path":"crops\\表格 1.png"},
        {"evidence_id":"d2_p1_a","excerpt":"flag false"},
        {"evidence_id":"d1_p1_b","excerpt":"unit mm"},
        {"evidence_id":"d1_p2_a","excerpt":"unverified","crop_path":"crops/missing.png"}]
    index.write_text("".join(json.dumps(r,ensure_ascii=False)+"\n" for r in records),encoding="utf-8-sig")
    def invoke(action,expected=0):
        args=[sys.executable,"-B",str(TOOLS/"contract_guard.py"),action,"--case",case,"--result",result]
        if action=="finalize":
            args+=["--evidence",index,"--patch-if-present",patch,"--output-root",out,"--strict"]
        cp=subprocess.run(args,cwd=folder,capture_output=True,encoding="utf-8",errors="replace",timeout=45)
        assert cp.returncode==expected,(cp.returncode,cp.stdout[-600:],cp.stderr[-300:])
    def row(key,v,eid):
        return {"path":"/answer/"+key,"value":v,"reason":"Synthetic measurement","evidence_ids":[eid]}
    invoke("init")
    save(result,read(result))  # emulate an editor saving a BOM
    rows=[row("count",0,"d1_p1_a"),row("flag",False,"d2_p1_a"),row("unit","mm","p1_b")]
    save(patch,dict(status="success",patches=rows))
    invoke("finalize")
    doc=read(result)
    assert set(doc)=={"case_id","status","answer"} and doc["case_id"]=="007" and doc["status"]=="success"
    assert doc["answer"]["flag"] is False and type(doc["answer"]["count"]) is int and doc["answer"]["count"]==0
    assert published.read_bytes()==png(128)
    assert read(proof)["field_provenance"][-1]["evidence_ids"]==["d1_p1_b"]
    def snapshot():
        return tuple(path.read_bytes() for path in (result,proof,published))
    frozen=snapshot()
    source.write_bytes(png(63))
    bad=[
        dict(patches=[row("unit","m","p1_a")]),  # ambiguous alias
        dict(patches=[row("unit","m","missing")]),
        dict(patches=[row("unit","m","d1_p2_a")]), # missing preview
        dict(patches=[row("unit","  ","d1_p1_b")]),
        dict(patches=[row("extra",0,"d1_p1_a")]),
        dict(patches=[row("count",False,"d1_p1_a")]),
        dict(case_id=7,patches=[rows[0]]),
        dict(patches=[dict(rows[1],evidence_ids=[])]),
    ]
    for candidate in bad:
        save(patch,candidate)
        invoke("finalize",2)
        assert snapshot()==frozen,candidate
    source.write_bytes(png(128))
    save(patch,dict(patches=[rows[2]]))
    invoke("finalize")
    assert {e["path"] for e in read(proof)["field_provenance"]}=={r["path"] for r in rows}
    save(patch,dict(status="success",patches=[dict(rows[2],value="",evidence_ids=[],non_answer_status="unreadable",reason="Unit cell occluded")]))
    invoke("finalize")
    assert read(result)["status"]=="partial"
    data["case_id"]="008";save(case,data)
    frozen=snapshot()
    invoke("finalize",2)
    assert snapshot()==frozen
    invoke("init")
    assert read(result)["case_id"]=="008" and not read(proof)["field_provenance"]
    print(json.dumps({"passed":True,"closed_schema":True,"rejected_edits":len(bad),"incremental_evidence":True,
                     "old_result_and_preview_preserved":True,"cross_case_rejected":True}))

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as folder:
        check(Path(folder))
