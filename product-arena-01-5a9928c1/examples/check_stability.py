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
    article=tmp/"essay"
    article.mkdir()
    lines=["The note was partly illegible.","The delay was 8 ms."]+[f"Trial {i} measured a delay of {i} ms." for i in range(1,49)]+["The delay was 8 ms."]
    target=["原注部分无法辨认。","延迟为 8 ms。"]+[f"第 {i} 次试验的延迟为 {i} ms。" for i in range(1,49)]+["延迟为 8 ms。"]
    lines.append("The delay was 7 ms.")
    target.append("延迟为 7 ms。")
    (article/"first.txt").write_text("\n".join(lines[:-1]),encoding="utf-8")
    (article/"second.txt").write_text(lines[-1],encoding="utf-8")
    w=tmp/"index"
    f.inventory(article,w)
    initial=tmp/"initial.json"
    sys.argv=["translate.py","seed",str(w),str(initial)]
    a.main(True)
    data=read(initial)
    data["terms"]={"delay":"延迟"}
    ids=[r["id"] for r in data["rows"]]
    assert len(ids)==len(lines)==52
    lookup=dict(zip(ids,target))
    def clone(obj):return json.loads(json.dumps(obj))
    def render(p,label):
        fp=tmp/(label+".json")
        write(fp,p)
        d=tmp/label
        a.build(f.Audit(w,fp,d),True)
        return read(d/"audit.json"),(d/"translation.md").read_text(encoding="utf-8")
    def complete(packet):
        for row in packet["rows"]:
            row.update(after=lookup[row["id"]],reason="Preserve the reported measurement.")
    # Same setting, same two edits. First entry needs the original image.
    plan=clone(data)
    packet=clone(rt.take_batch(w,plan,True,2,3500))
    complete(packet)
    packet["rows"][0].update(after="",reason="",uncertainty="Source page is incomplete, check the original.")
    rt.merge(w,plan,packet,True)
    following=rt.take_batch(w,plan,True,1,3500)
    pending,_=render(plan,"incomplete")
    delayed=next(x for x in pending["flags"] if x["item"]==ids[0] and x["code"]=="missing_target")
    result={"rows":len(ids),"pending_count":following["pending"],
            "first_unresolved_stays_pending":ids[0] in pending["data"]["missing_ids"],
            "deferral_note_preserved":"original" in str(delayed["detail"]),
            "next_id_after_deferral":following["selected_ids"][0],
            "new_row_available":following["selected_ids"]==ids[2:3],
            "previous_target_available":target[1] in json.dumps(following.get("context",{}),ensure_ascii=False)}
    # Try dropping an assigned row while also changing the selected-id list.
    cropped=clone(rt.take_batch(w,data,True,3,3500))
    cropped["rows"]=cropped["rows"][:-1];cropped["selected_ids"]=cropped["selected_ids"][:-1]
    complete(cropped)
    try:
        rt.merge(w,clone(data),cropped,True)
        result["cropped_batch_refused"]=False
    except ValueError:
        result["cropped_batch_refused"]=True
    # An output placeholder must never be counted as translated.
    full=clone(data)
    complete(full)
    bad=clone(full)
    bad["rows"][0]["after"]="[待核原文]"
    audit,_=render(bad,"placeholder")
    result["placeholder_filled"]=audit["data"]["filled"]
    result["placeholder_excluded"]=ids[0] in audit["data"]["missing_ids"]
    drift=clone(full)
    drift["rows"][-2]["after"]="延迟达 8 ms。"
    audit,_=render(drift,"drift")
    result["duplicate_source_drift_flagged"]=any(z["code"]=="review_repeated_rendering" and z["item"]==ids[-2] for z in audit["flags"])
    # All formats must produce the same text when no deferral is requested.
    positive,gold=render(full,"gold")
    assert gold.splitlines()==target[:51]+["",target[-1]]
    assert not positive["errors"]
    assert not any(z["code"]=="review_repeated_rendering" for z in positive["flags"])
    runs=0
    for count in (2,7,13):
        plan2=clone(data)
        seen=[]
        for turn in range(len(lines)+1):
            selected=clone(rt.take_batch(w,plan2,True,count,3500))
            if not selected["rows"]:
                break
            seen.extend(selected["selected_ids"])
            complete(selected)
            rt.merge(w,plan2,selected,True)
        final,text=render(plan2,f"pass{count}")
        assert seen==ids and text==gold and final["data"]["filled"]==len(ids)
        assert not final["errors"] and final["data"]["term_counts"]["delay"]==[51,51]
        runs+=1
    result["complete_stable_batch_sizes"]=runs
    if result["new_row_available"]:
        for turn in range(8):
            packet=clone(rt.take_batch(w,plan,True,10,3500))
            if not packet["rows"]:
                break
            complete(packet)
            rt.merge(w,plan,packet,True)
        assert packet["pending"]==1 and packet["deferred_ids"]==[ids[0]]
        retry=clone(rt.take_batch(w,plan,True,1,3500,retry=True))
        assert retry["selected_ids"]==[ids[0]]
        complete(retry)
        rt.merge(w,plan,retry,True)
        audit,text=render(plan,"recovered")
        result["retry_rebuild_equal"]=text==gold and audit["data"]["filled"]==52 and not audit["errors"]
        # A batch beginning at the next file cannot pick up a previous document's target.
        partial=clone(full)
        partial["rows"][-1].update(after="",reason="")
        packet=rt.take_batch(w,partial,True,1,3500)
        result["file_boundary_respected"]=packet["context"][ids[-1]]["previous_target"] is None
    return result

if __name__=="__main__":
    base=Path(sys.argv[1]) if len(sys.argv)==2 else Path(__file__).resolve().parents[1]
    report=execute(base,test)
    report["word_symbol"]=execute(base,lambda tmp,a,rt,f:notation_probe(tmp,a,rt,f,True))
    print(json.dumps(report,ensure_ascii=False))
    if base==Path(__file__).resolve().parents[1]:
        assert report["word_symbol"]=={"aligned_bound_no_hard_error":2,"opposite_bound_detected":True,"real_negation_retained":True}
        assert all(report[k] for k in ("first_unresolved_stays_pending","deferral_note_preserved",
                     "new_row_available","previous_target_available","cropped_batch_refused","placeholder_excluded",
                     "duplicate_source_drift_flagged","retry_rebuild_equal","file_boundary_respected"))
        assert report["pending_count"]==51 and report["placeholder_filled"]==51
