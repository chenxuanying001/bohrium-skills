"""Synthetic bibliography. Local checks with no downloads."""
import json,sys,tempfile,contextlib,io,copy
from pathlib import Path
def probe(root,strict=True):
    import folio,citations,library
    inp=root/"inputs";out=root/"out";w=root/"work"
    inp.mkdir()
    folio.save(inp/"a.md","First finding [5].\nSecond finding [3].\n")
    folio.save(inp/"b.bib","""@article{one,
 author = {Lee, A}, title={Clock rates},
 year={2020}, journal={Delta}, doi={10.0000/d100}
}
@article{two,
 author = {Lee, A}, title={Angle distributions},
 year={2020}, journal={Delta}, doi={10.0000/d1001}
}
""")
    folio.save(inp/"c.ris","TY  - JOUR\nAU  - Chan\nTI  - Evening\nPY  - 2020\nER  - \nTY  - JOUR\nAU  - Lee\nTI  - Morning\nPY  - 2020\nER  - \n")
    folio.save(inp/"d.txt","First finding at noon.\nSecond finding at night.\n")
    with contextlib.redirect_stdout(io.StringIO()):
        folio.inventory(inp,w);library.catalog(w)
    rows=folio.records(w);catalog=folio.load(w/"catalog.json")
    assert len(catalog)==4
    overlap=[sorted(set(catalog[i]["refs"])&set(catalog[i+1]["refs"])) for i in [0,2]]
    def sources(name,a,b):
        return [k for k,v in rows.items() if v["file"]==name and a<=v["loc"]["line"]<=b]
    refs=copy.deepcopy(catalog[:2])
    for i,obj in enumerate(refs):
        obj['refs']=sources("b.bib",4*i+1,4*i+4)
    first,second=sources("d.txt",1,2)
    plan={"references":refs,"scope":["S00001","S00002"],"style":"author-year","citations":[]}
    for i,k in enumerate(["one","two"]):
        plan["citations"].append({"sid":plan["scope"][i],"match":["[5]","[3]"][i],"keys":[k],
             "support":{k:{"refs":[[first,second][i]],"status":"direct","basis":"Synthetic observation"}}})
    def run(ob):
        folio.save(w/"plan.json",ob)
        with contextlib.redirect_stdout(io.StringIO()):
            citations.build(folio.Audit(w,w/"plan.json",out))
        return [r["code"] for r in folio.load(out/"audit.json")["flags"]]
    good=run(plan);man=(out/"manuscript.md").read_text(encoding="utf-8")
    assert not good and "(Lee, 2020b)" in man and "(Lee, 2020a)" in man
    def test(change):
        p=copy.deepcopy(plan)
        change(p)
        return run(p)
    doi=test(lambda p:p["references"][1].update(doi="10.0000/d10"))
    same=test(lambda p:p["citations"][0]["support"]["one"].update(refs=["S00001"]))
    metadata=test(lambda p:p["citations"][0]["support"]["one"].update(refs=[refs[0]["refs"][1]]))
    mix=test(lambda p:p["references"][1].update(refs=refs[1]["refs"]+refs[0]["refs"],title="Clock rates"))
    invalid=test(lambda p:p["citations"][0].update(start="two")) if strict else []
    result=dict(shared_rows=[len(v) for v in overlap],prefix_doi=doi,circular=same,metadata_only=metadata,mixed_fields=mix,clean=good,invalid_offset=invalid)
    print(json.dumps(result))
    if strict:
        assert overlap==[[],[]] and "doi_unverified" in doi
        assert "circular_support" in same and "metadata_is_not_support" in metadata
        assert "mixed_record_metadata" in mix and "span_changed" in invalid
        assert not test(lambda p:p.update(style="numeric",scope=p["scope"][::-1]))
        assert folio.load(out/"crosswalk.json")["first_appearance"]=={"two":1,"one":2}
    return result
if __name__=="__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
    with tempfile.TemporaryDirectory() as work:
        probe(Path(work))
