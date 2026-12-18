"""Replay fixed, local illustrative checks with either copy of one application."""
import contextlib, io, json, sys, tempfile
from pathlib import Path

def read(p):
    return json.loads(Path(p).read_text(encoding='utf-8-sig'))

def write(p,obj):
    Path(p).write_text(json.dumps(obj,ensure_ascii=False,indent=2), encoding="utf-8")

def execute(root,main):
    import os
    sys.path.insert(0,str(root.resolve()/"scripts"))
    import alignment, roundtrip, folio
    with tempfile.TemporaryDirectory(prefix="repeat ") as home:
        tmp=Path(home)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return main(tmp,alignment,roundtrip,folio)



def notation_probe(tmp,a,rt,f,trans):
    examples=[
        ("We recorded at least 12 cycles.","我们记录了 ≥12 个周期。" if trans else "We recorded ≥12 cycles."),
        ("We recorded at most 15 cycles.","我们记录了 ≤15 个周期。" if trans else "We recorded ≤15 cycles."),
        ("We recorded at most 14 cycles.","我们记录了 ≥14 个周期。" if trans else "We recorded ≥14 cycles."),
        ("We did not record at least 17 cycles.","我们记录了 ≥17 个周期。" if trans else "We recorded ≥17 cycles."),
    ]
    src=tmp/"bounds.txt"
    src.write_text("\n".join(before for before,_ in examples),encoding="utf-8")
    w=tmp/"bounds_inventory"
    f.inventory(src,w)
    rows=[{"id":k,"after":after,"reason":"Boundary notation probe.","kind":"register"}
          for k,(_,after) in zip(f.records(w),examples)]
    plan=tmp/"notation.json"
    write(plan,{"sentences":False,"terms":{"cycles":"周期" if trans else "cycles"},"rows":rows})
    out=tmp/"notation"
    a.build(f.Audit(w,plan,out),trans)
    audit=read(out/"audit.json")
    by_id=[[x for x in audit["flags"] if x["item"]==row["id"]] for row in rows]
    return {"aligned_bound_no_hard_error":sum(not any(z["level"]=="error" for z in row) for row in by_id[:2]),
            "opposite_bound_detected":any(z["code"]=="review_bound_direction" for z in by_id[2]),
            "real_negation_retained":any(z["code"]=="review_negation" for z in by_id[3])}


def test(tmp,a,rt,f):
    pairs=[
      ("pairs","Alpha and Beta required 12 ms and 18 ms, respectively.","Alpha and Beta took 18 ms and 12 ms, respectively.","review_parallel_binding"),
      ("pairs_reverse","Alpha and Beta required 12 ms and 18 ms, respectively.","Beta and Alpha took 18 ms and 12 ms, respectively.",None),
      ("pairs_zh","甲型与乙型的延迟分别为 12 ms 和 18 ms。","甲型和乙型的延迟分别是 18 ms 和 12 ms。","review_parallel_binding"),
      ("pairs_zh_reverse","甲型与乙型的延迟分别为 12 ms 和 18 ms。","乙型和甲型的延迟分别是 18 ms 和 12 ms。",None),
      ("upper_to_lower","The sample contained at most 12 objects.","The sample comprised at least 12 objects.","review_bound_direction"),
      ("bounded_zh","每组至多 14 个样本。","各组至少 14 个样本。","review_bound_direction"),
      ("equal_bound","There were at least 14 entries.","There were no fewer than 14 entries.",None),
      ("strict_bound","The response took less than 12 ms.","The response took at most 12 ms.","review_bound_direction"),
      ("bound_reorder","There were at least 8 and at most 12 entries.","There were at most 12 and at least 8 entries.",None),
      ("bound_swap","There were at least 8 and at most 12 entries.","There were at most 8 and at least 12 entries.","review_bound_direction"),
      ("groups_instead","The latency of Alpha was 12 ms and that of Beta was 18 ms.","Alpha took 12 ms and Beta took 18 ms.",None),
      ("untouched","The device needs approximately 12 ms.","The device requires approximately 12 ms.",None)]
    article=tmp/"text.txt"
    article.write_text("\n".join(x[1] for x in pairs),encoding="utf-8")
    w=tmp/"inventory"
    f.inventory(article,w)
    plan=tmp/"plan.json"
    sys.argv=["polish.py","seed",str(w),str(plan),"--no-sentences"]
    a.main(False)
    data=read(plan)
    data["terms"]={k:k for k in ["Alpha","Beta","甲型","乙型"]}
    for r,(_,original,edited,want) in zip(data["rows"],pairs):
        assert r["before"]==original
        r.update(after=edited,kind="clarity",reason="Test a revised wording with the values held fixed.")
    write(plan,data)
    out=tmp/"edit"
    a.build(f.Audit(w,plan,out),False)
    audit=read(out/"audit.json")
    alerts={"review_parallel_binding","review_bound_direction"}
    cases=[]
    decisions=read(out/"choices.json")
    lookup={r["id"]:r for r in decisions["rows"]}
    annotated=[]
    for r,(case,before,after,want) in zip(data["rows"],pairs):
        flags={x["code"] for x in audit["flags"] if x["item"]==r["id"]}
        problems=flags & alerts
        cases.append({"id":case,"wanted":want,"signals":sorted(problems),
                      "pass":problems==({want} if want else set())})
        if want:
            item=lookup[r["id"]]
            if want in item.get("review_codes",[]) and item.get("source",{}).get("loc",{}).get("line")==int(r["id"][1:]):
                annotated.append(r["id"])
            item.update(decision="revert",note="The change would alter the quantified claim.")
    stale=json.loads(json.dumps(decisions))
    stale["rows"][0]["review_codes"]=[]
    try:
        rt.decide(w,json.loads(json.dumps(data)),stale)
        refused=False
    except ValueError:
        refused=True
    decided=rt.decide(w,data,decisions)
    expected=[before if want else after for case,before,after,want in pairs]
    assert [r["after"].strip() for r in data["rows"]]==expected
    revised=tmp/"revised.json"; write(revised,data)
    texts=[]
    for n in range(3):
        checked=tmp/f"checked{n}"
        a.build(f.Audit(w,revised,checked),False)
        corrected=read(checked/"audit.json")
        assert not [x for x in corrected["flags"] if x["code"] in alerts]
        texts.append((checked/"manuscript.md").read_text(encoding="utf-8"))
    assert len(set(texts))==1 and texts[0].strip().split("\n\n")==expected
    return {"signals":sum(bool(x["wanted"]) and x["pass"] for x in cases),"controls":sum(not x["wanted"] and x["pass"] for x in cases),
            "guarded_decisions":len(annotated),"tampered_review_refused":refused,"reverted":len(decided["reverted"]),
            "kept":decided["kept"],"consistent_rebuilds":len(texts),"cases":cases}

if __name__=="__main__":
    base=Path(sys.argv[1]) if len(sys.argv)==2 else Path(__file__).resolve().parents[1]
    report=execute(base,test)
    report["word_symbol"]=execute(base,lambda tmp,a,rt,f:notation_probe(tmp,a,rt,f,False))
    print(json.dumps(report,ensure_ascii=False))
    if base==Path(__file__).resolve().parents[1]:
        assert report["word_symbol"]=={"aligned_bound_no_hard_error":2,"opposite_bound_detected":True,"real_negation_retained":True}
        assert report["signals"]==report["controls"]==report["guarded_decisions"]==6
        assert report["tampered_review_refused"]
