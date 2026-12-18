"""Synthetic fixture and evidence binding regression. Input extracted from a local example PDF."""
from pathlib import Path
import argparse,copy,json,subprocess,sys,tempfile
from pptx import Presentation

def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))
def write(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False),encoding="utf8")

def sample(root,home,review):
    scripts=root/"scripts"
    sys.path.insert(0,str(scripts.resolve()))
    import template_and_deck_builder as builder
    import review_text as editor
    from self_benchmark import generate_example_fixtures
    inp=home/"input"
    generate_example_fixtures(inp)
    work,out=home/"work",home/"out"
    def run(mode,*extra):
        p=subprocess.run([sys.executable,"-B",scripts/"ppt_toolkit.py",mode,"--case",inp/"case.json","--work",work,"--output",out,*extra],
            capture_output=True,encoding="utf8",errors="replace",timeout=160)
        assert p.returncode==0,(mode,p.stdout[-300:],p.stderr[-390:])
    run("extract-and-inspect")
    draft=load(work/"draft_deck_spec.json")
    paper=load(work/"paper_evidence.json")
    table=next(t for t in paper["tables"] if t["id"]=="Table 1")
    raw=table["structured_rows"]
    clone=copy.deepcopy(table)
    clone.update(doc_id="doc_02",scoped_id="doc_02::Table 1",source_path="second.pdf")
    clone["structured_rows"][-1][2]="71.0"
    bundle={"tables":[table,clone],"figures":paper["figures"]}
    bydoc,byid=builder._build_scoped_visual_lookup(bundle)
    def resolve(visual,links=None):
        return builder._resolve_visual_for_slide({"visual":visual,"evidence_links":links or []},bydoc,byid,6,[],[])
    # Same short ID in two documents. Only uniquely identified evidence can bind.
    scoped=resolve({"visual_id":"Table 1","doc_id":"doc_02","visual_type":"native_table"})
    assert scoped["rows"][-1][2]=="71.0"
    flags={}
    flags["ambiguous_withheld"]=resolve({"visual_id":"Table 1"}) is None
    flags["unknown_doc_withheld"]=resolve({"visual_id":"Table 1","doc_id":"doc_99"}) is None
    flags["contradictory_scope_withheld"]=resolve({"visual_id":"doc_02::Table 1","doc_id":"doc_01"}) is None
    selective=resolve({"visual_id":"Table 1"},[{"doc_id":"doc_01","figure_or_table_id":"Fig. 1"},
              {"doc_id":"doc_02","figure_or_table_id":"Table 1"}])
    flags["matching_link_chosen"]=bool(selective and selective["doc_id"]=="doc_02")
    scoped=resolve({"visual_id":"Table 1","doc_id":"doc_01","page":8})
    flags["correct_page"]=scoped["page"]==table["page"]
    swapped=copy.deepcopy(raw)
    swapped[-1][2],swapped[-2][2]=swapped[-2][2],swapped[-1][2]
    stale=resolve({"visual_id":"Table 1","doc_id":"doc_01","visual_type":"native_table","table_rows":swapped})
    flags["source_rows_preserved"]=stale is not None and stale["rows"]==raw
    selected=[raw[0],raw[-1]]
    valid=resolve({"visual_id":"Table 1","doc_id":"doc_01","visual_type":"native_table","table_rows":selected})
    flags["exact_excerpt_allowed"]=valid is not None and valid["rows"]==selected
    first,second=paper["figures"][:2]
    wrong=resolve({"visual_id":first["id"],"doc_id":"doc_01","image_path":second["crop_path"]})
    flags["source_crop_preserved"]=wrong is not None and Path(wrong["image_path"]).read_bytes()==Path(first["crop_path"]).read_bytes()
    flags["schematic_not_promoted"]=resolve({"visual_id":first["id"],"doc_id":"doc_01","evidence_kind":"experimental_data"})["evidence_kind"]==first["evidence_kind"]
    item=next(s for s in draft["slides"] if (s.get("visual") or {}).get("visual_id")=="Table 1")
    patch={"draft_sha256":editor.version(draft),"edits":[{"slide":item["slide_number"],"title":"延迟为 38.5 s"}]}
    try:editor.apply_reviews(draft,patch)
    except ValueError:flags["unit_swap_rejected"]=True
    else:flags["unit_swap_rejected"]=False
    patch["edits"][0]["title"]="消融方案的延迟为 35.1 ms"
    try:editor.apply_reviews(draft,patch)
    except ValueError:flags["explicit_column_unit_accepted"]=False
    else:flags["explicit_column_unit_accepted"]=True
    # Deliberately swap two values in a table cached by the editable plan.
    deck=copy.deepcopy(draft)
    if review:
        changes=load(review)
        changes["draft_sha256"]=editor.version(draft)
        deck=editor.apply_reviews(draft,changes)
    localized={"draft_sha256":editor.version(deck),"edits":[
        {"slide":1,"audience_label":"同行学术会议报告"},
        {"slide":3,"display_caption":"双通道稀疏注意力的局部窗口与谱路由流程"},
        {"slide":5,"display_caption":"各方法的端到端延迟与准确率（48 项任务，均值 ± 标准差，p < 0.01）"},
        {"slide":6,"display_caption":"64k 上下文下的准确率、延迟与峰值显存"}]}
    before=copy.deepcopy(deck)
    try:deck=editor.apply_reviews(deck,localized)
    except ValueError:
        if hasattr(editor,"column_measurements"):raise
    flags["original_captions_retained"]=all(
        a["evidence_links"]==b["evidence_links"] and
        (a.get("visual") or {}).get("caption")== (b.get("visual") or {}).get("caption")
        for a,b in zip(before["slides"],deck["slides"]))
    page=deck["slides"][item["slide_number"]-1]
    page["visual"]["table_rows"]=swapped
    write(work/"stressed_spec.json",deck)
    run("build-deck","--spec",work/"stressed_spec.json")
    result=Presentation(next(out.glob("*.pptx")))
    flags["localized_cover"]=any("同行学术会议报告" in s.text and "10 分钟" in s.text
                                  for s in result.slides[0].shapes if s.has_text_frame)
    flags["localized_caption_and_id"]=all(
        any(e["display_caption"] in s.text and label in s.text and "a:buNone" in s._element.xml
            for s in result.slides[e["slide"]-1].shapes if s.has_text_frame)
        for e,label in zip(localized["edits"][1:],["图 1","图 2","表 1"]))
    tables=[s.table for sl in result.slides for s in sl.shapes if s.has_table]
    assert len(tables)==1
    actual=[[c.text for c in r.cells] for r in tables[0].rows]
    flags["reopened_table_matches"]=actual==raw
    return {"checks":flags,"slides":len(result.slides),"data_cells":sum(map(len,raw)),
      "matching_cells":sum(a==b for rr,ar in zip(raw,actual) for a,b in zip(rr,ar)),
      "latency_column":[r[2] for r in actual[-2:]],
      "source_latencies":[r[2] for r in raw[-2:]],"native_tables":len(tables),
      "notes":sum(bool(sl.notes_slide.notes_text_frame.text.strip()) for sl in result.slides)}
def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--keep",type=Path)
    ap.add_argument("--compare",type=Path)
    ap.add_argument("--fixture-review",type=Path,help="Optional local wording for the generated synthetic slides")
    opt=ap.parse_args()
    root=opt.compare or Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="figure ") as tmp:
        home=opt.keep or Path(tmp)
        if opt.keep:home.mkdir(parents=True,exist_ok=False)
        result=sample(root,home,opt.fixture_review)
        print(json.dumps(result,ensure_ascii=False))
        if not opt.compare:
            assert all(result["checks"].values()) and result["slides"]==result["notes"]==8
if __name__=="__main__":main()
