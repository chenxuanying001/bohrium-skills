"""Regenerate old number links, then perturb library and manuscript order."""
import copy,contextlib,io,json,sys,tempfile
from pathlib import Path

def run(tmp,strict=True):
    import folio,citations
    w,o,inp=tmp/'work',tmp/'out',tmp/'input'
    inp.mkdir()
    folio.save(inp/'a.txt','Beta [7].\nAlpha ［２–４，7］.\n')
    refs=[]
    data=[]
    for k in ['aa','bb','cc','zz']:
        tag='aa' if k=='zz' else k
        item=dict(id=k,author='Demo',year=2024,journal='Trials',title='Finding '+tag,
                  doi='10.0000/'+tag,refs=[f'S{len(data)+3:05}'])
        data.append(f"Demo 2024 Trials Finding {tag} 10.0000/{tag}")
        refs.append(item)
    folio.save(inp/'b.txt','\n'.join(data)+'\n')
    with contextlib.redirect_stdout(io.StringIO()): folio.inventory(inp,w)
    p=dict(references=refs,scope=['S00001','S00002'],old_numbers={'2':'zz','3':'cc','4':'aa','7':'bb'},
           citations=[dict(sid='S00001',match='[7]',resolve_old=True),dict(sid='S00002',match='［２–４，7］',resolve_old=True)])
    def generate(plan):
        folio.save(w/'plan.json',plan)
        with contextlib.redirect_stdout(io.StringIO()): citations.build(folio.Audit(w,w/'plan.json',o))
        return folio.load(o/'crosswalk.json'),[x['code'] for x in folio.load(o/'audit.json')['flags']],(o/("body.tex" if plan.get("style")=="latex" else "manuscript.md")).read_text(encoding='utf8').split('\n\n##')[0]
    a,flags,body=generate(p)
    p['references'].reverse()
    p['citations'].reverse()
    b,_,again=generate(p)
    p['scope'].reverse()
    c,_,new=generate(p)
    missing=copy.deepcopy(p)
    del missing['old_numbers']['3']
    d,errors,broken=generate(missing)
    mismatch=copy.deepcopy(p)
    mismatch['citations'][0]['keys']=['aa']
    _,changed,original=generate(mismatch)
    overlap=copy.deepcopy(p)
    overlap['citations'].append(dict(sid='S00002',match='２–４',keys=['cc']))
    _,bad,_=generate(overlap)
    print(json.dumps(dict(normal=body,reordered=new,library_stable=a['id_map']==b['id_map'],
                          partial_left_intact='［２–４，7］' in broken,flags=sorted(set(flags))),ensure_ascii=False))
    if strict:
        assert set(flags)<={'metadata_only_check'} and body==again=='Beta [1].\n\nAlpha [1, 2, 3].'
        assert a['id_map']==b['id_map'] and b['id_map']['zz']=='aa'
        assert new=='Alpha [1, 2, 3].\n\nBeta [3].'
        assert c['first_appearance']=={'aa':1,'cc':2,'bb':3}
        assert len(c['citation_index']['bb'])==2 and c['points'][0]['old_numbers']==[2,3,4,7]
        assert 'unresolved_old_numbers' in errors and '［２–４，7］' in broken and d['first_appearance']=={'bb':1}
        assert 'citation_set_changed' in changed and '［２–４，7］' in original
        assert 'overlapping_citation_spans' in bad
        p['style']='latex'
        assert r'\cite{aa,cc,bb}' in generate(p)[2]
        p['style']='superscript'
        assert 'Beta <sup>3</sup>' in generate(p)[2]
        assert citations.parse_marker('[3–1]') is None and citations.parse_marker('[1–90000]') is None

if __name__=='__main__':
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder))
