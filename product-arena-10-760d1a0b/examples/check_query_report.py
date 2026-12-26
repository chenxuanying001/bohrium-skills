"""Re-read a bilingual table, markup and GraphML without any external libraries."""
from pathlib import Path
from tempfile import TemporaryDirectory
from hashlib import sha256
from xml.etree import ElementTree as ET
import json, sys
from check_candidate import ROOT, save, index, run, load, rows, probe

def study(folder):
    src=folder/"input"
    src.mkdir(parents=True)
    papers={
        "A":["台架试验采用激光扫描仪（LS）。","台架的激光扫描仪记录一个指标。","它测量的是深度。"],
        "B":["复核实验显示，台架的激光扫描仪不测量深度。"],
        "C":["另一个系统把光照传感器简称为 LS。","光照传感器在室内测量照度。"]}
    for k,lines in papers.items():
        save(src/(k+".json"),dict(source_id=k,paragraphs=[dict(paragraph_id="p"+str(i+1),text=v) for i,v in enumerate(lines)]))
    _,records=index(ROOT,folder)
    by_text={r["text"]:r["id"] for r in records}
    def refs(k,*idx):return [by_text[papers[k][j-1]] for j in idx]
    plan=load(ROOT/"examples/plan.json")
    plan.update(language="zh",required_sources=list(papers))
    a,b,c=plan["nodes"]
    a.update(label="台架试验",refs=refs("A",1))
    b.update(label="激光扫描仪",refs=refs("A",1,2)+refs("B",1),merge_basis="两篇材料均指同一类设备，保留各自观察。",scope="concept")
    c.update(label="深度",refs=refs("A",3)+refs("B",1),merge_basis="两篇材料均讨论深度。",scope="concept")
    plan["nodes"].extend([dict(id="d",label="光照传感器",type="Method",aliases=["LS"],merge_basis="第三篇明示简称，单独留存。",refs=refs("C",1,2)),
                          dict(id="e",label="照度",type="Metric",refs=refs("C",2))])
    u,v=plan["edges"]
    u.update(condition="台架",refs=refs("A",1),basis="试验明示仪器名称。")
    v.update(condition="台架",refs=refs("A",2,3),basis="前一段说明仪器，后一段用代词指回该仪器并给出所测变量。")
    plan["edges"].extend([dict(v,polarity="negative",refs=refs("B",1),basis="复核实验报告了相反的观察。"),
                          dict(v,source="d",target="e",condition="室内",refs=refs("C",2),basis="材料明示测量对象。")])
    plan["queries"]=[
        dict(question="材料 A 第三段能否单独说明是哪种仪器测量深度？",source_id="A",paragraph_id="p3",relation="measures"),
        dict(question="两篇材料对台架仪器的结论是否一致？",start="激光扫描仪",end="深度"),
        dict(question="只凭 LS 能否确定是哪种设备？",start="LS"),
        dict(question="从深度沿材料 A 反查，能追溯到哪项试验？",start="深度",end="台架试验",incoming=True,depth=2,source_id="A"),
        dict(question="材料 C 是否支持测量深度？",source_id="C",start="LS",end="深度"),
        dict(question="材料 C 的 LS 测量什么？",source_id="C",start="LS")]
    out=run(ROOT,folder,"graph.py",plan,"report")
    audit=load(out/"audit.json")
    assert not audit["errors"],audit["flags"]
    for name,digest in audit["artifact_sha256"].items():
        assert sha256((out/name).read_bytes()).hexdigest()==digest
    g=load(out/"graph.json")
    assert len(g["conflicts"])==1 and set(g["paper_coverage"])==set(papers)
    tree=ET.parse(out/"graph.graphml")
    for kind in ("node","edge"):
        table={x["id"]:x for x in g[kind+"s"]}
        assert {x.get("id"):json.loads(x.find("{*}data").text) for x in tree.findall(".//{*}"+kind)}==table
    sys.path.insert(0,str(ROOT/"scripts"))
    from deliver import propose
    raw=propose({"case_id":"011"},out)
    assert raw["result"]["nodes"]==g["nodes"] and raw["result"]["edges"]==g["edges"]
    assert raw["result"]["queries"]==load(out/"queries.json")
    assert raw["result"]["content"]==(out/"query_answers.md").read_text(encoding="utf8")
    limited=propose({"case_id":"011","output_contract":{"type":"object","additionalProperties":False,
            "properties":{"case_id":{"type":"string"},"result":{"type":"object","additionalProperties":False,
              "properties":{"edges":{"type":"array"},"text":{"type":"string"}}}}}},out)
    assert limited=={"case_id":"011","result":{"edges":g["edges"],"text":raw["result"]["content"]}}
    answers=[r["result"] for r in load(out/"queries.json")]
    report=(out/"query_answers.md").read_text(encoding="utf8").split("\n## ")[1:]
    assert len(report)==6 and all(p["question"] in t for p,t in zip(plan["queries"],report))
    assert "**命中**　A / p3" in report[0] and "**上下文**　A / p2" in report[0]
    assert "不同结论" in report[0] and "未独立" in report[0]
    assert "B · measures · 否定" in report[1] and "A · measures · 肯定" in report[1]
    assert "肯定" in report[1] and "否定" in report[1] and "B / p1" in report[1]
    assert set(answers[2]["options"])=={"d","b"} and "名称不唯一" in report[2]
    assert "深度 (c) ← 激光扫描仪 (b) ← 台架试验 (a)" in report[3]
    assert answers[4]["state"]=="no_supported_path" and "不能据此" in report[4]
    assert "光照传感器 (d)" in report[5] and "照度 (e)" in report[5] and "激光扫描仪" not in report[5]
    from graph import inspect_query
    from query_report import render
    q=dict(start="深度",end="台架试验",incoming=True,depth=2)
    steps=inspect_query(g,q)
    assert len(steps["paths"])==2 and sum(bool(x.get("cross_source_only")) for x in steps["paths"])==1
    for lang,warning in [("zh","跨篇连接"),("en","Cross-paper path")]:
        assert render(g,[dict(query=q,result=steps)],lang).count(warning)==1
    assert "跨篇连接" not in report[3]
    for i,ans in enumerate(answers):
        hits=ans.get("edges",[])+[e for p in ans.get("paths",[]) for e in p["edges"]]
        indexed={e["id"]:e for e in hits}
        rows_i=[r for r in rows(out/"query_review.csv") if r["query"]==str(i+1) and r["edge_id"]]
        assert len(rows_i)==len(indexed)
        for row in rows_i:
            e=indexed[row["edge_id"]]
            assert e["id"] in report[i] and all(x["quote"] in report[i] for x in e["anchors"])
            for role in ("matched","context"):
                assert row[role+"_ids"]==" | ".join(e["anchors"][j]["id"] for j in e.get("selection",{}).get(role,[]))

if __name__=="__main__":
    with TemporaryDirectory() as t:
        folder=Path(t)
        assert all(probe(ROOT,folder).values())
        report=(folder/"first/query_answers.md").read_text(encoding="utf8")
        assert "depth (c) ← Laser Scan (b) ← Trial A (a)" in report and "This does not establish absence" in report
        assert "Different conclusions" in (folder/"extended/query_answers.md").read_text(encoding="utf8")
    if len(sys.argv)>1:
        study(Path(sys.argv[1]))
    else:
        with TemporaryDirectory() as t:
            study(Path(t))
    print("PASS · distinct sources, homonyms, contradictions, direction, evidence and export agreement")
