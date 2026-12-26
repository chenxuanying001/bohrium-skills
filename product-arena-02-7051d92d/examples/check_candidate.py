"""Exercise real file outputs using invented research fragments. No network."""
import contextlib, csv, io, json, sys, tempfile
from pathlib import Path
HERE=Path(__file__).resolve().parents[1]
ROOT=Path(sys.argv[1]).resolve() if len(sys.argv)>1 else HERE
sys.path.insert(0,str(ROOT/"scripts"))
import folio

def read(path):
    return path.read_text(encoding="utf-8-sig")
def sliced(content,span):
    return content[slice(*span)]

def test(home):
    src,w,o=home/"src",home/"work",home/"out"
    src.mkdir()
    import alignment
    original=["# Timing","The sensor show a delay of 8 ms [2]. This may depend on humidity.",
              "| Phase | Duration |","| --- | --- |","| Rise | 8 ms |","脉冲在低温条件下条件下保持稳定。"]
    revised=["# Timing","The sensor shows a lag of 8 ms [2]. This may depend on humidity.",
              "| Phase | Duration |","| --- | --- |","| Rise | 8 ms |","脉冲在低温条件下保持稳定。"]
    folio.save(src/"paper.md","\n".join(original))
    folio.inventory(src,w)
    records=folio.records(w)
    units=alignment.units(records,list(records),True)
    rows=[dict(id=x["id"],after=x["before"],kind="unchanged",reason="Checked against original.") for x in units]
    def edit(m,r,k,why,**kwargs):
        return dict(match=m,replacement=r,kind=k,reason=why,**kwargs)
    rows[1].update(after="",edits=[
        edit("show","shows","grammar","Match singular subject."),
        edit("delay","lag","terminology","Use the journal term.")])
    rows[2].update(after="",edits=[edit("may depend","depends","register","Would remove uncertainty.",decision="reject")])
    rows[-1].update(after="",edits=[edit("条件下","","clarity","删除重复词。",start=original[-1].rfind("条件下"))])
    plan=dict(terms={"delay":"lag","脉冲":"脉冲"},rows=rows,sentences=True)
    def generate():
        folio.save(w/"plan.json",plan)
        alignment.build(folio.Audit(w,w/"plan.json",o),False)
        return [e["code"] for e in folio.load(o/"audit.json")["flags"]]
    # Supply identical sentence text to either implementation before testing the edit interface alone.
    rows[1]["after"]="The sensor shows a lag of 8 ms [2]."
    rows[2]["after"]="This may depend on humidity."
    rows[-1]["after"]=revised[-1]
    flags=generate()
    aligned=folio.load(o/"alignment.json")
    clean=read(o/"manuscript.md")
    with (o/"changes.csv").open(encoding="utf-8-sig",newline="") as stream:
        changes=list(csv.DictReader(stream))
    trace=[(records[r["source"]["id"]]["text"],e) for r in aligned for e in r.get("edits",[])]
    back=len(trace)==4 and all(sliced(clean,e["manuscript_span"])==e["retained"] and
           sliced(src_text,e["source_span"])==e["original"] for src_text,e in trace)
    refusal=bool(trace and trace[2][1]["decision"]=="reject" and "may depend" in clean)
    for r in rows:
        if "edits" in r:
            r["after"]=""
    rows[1]["edits"][0]["decision"]="reject"
    generate()
    partial="The sensor show a lag of 8 ms [2]." in read(o/"manuscript.md")
    del rows[-1]["edits"][0]["start"]
    invalid="check_edits" in generate() and original[-1] in read(o/"manuscript.md")
    return dict(clean_text=clean=="\n".join(revised)+"\n",no_flags=not flags,
                intact_table="\n".join(revised[2:5]) in clean,independent_rejection=refusal,correct_hedge="This may depend on humidity." in clean,
                edits_roundtrip=back,selective_undo=partial,ambiguous_match_preserved=invalid,
                reasons="singular subject" in changes[1]["reason"] and "journal term" in changes[1]["reason"])

if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="case ") as tmp,contextlib.redirect_stdout(io.StringIO()):
        result=test(Path(tmp))
    print(json.dumps(result,ensure_ascii=False))
    if ROOT==HERE:
        assert all(result.values()),result

