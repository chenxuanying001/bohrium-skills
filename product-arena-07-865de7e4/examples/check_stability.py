"""Compare two compilable projects, one containing unnoticed scientific changes."""
import json,subprocess,sys,tempfile,shutil
from pathlib import Path
def run(tmp,skill,strict=True,engine='none'):
    src=tmp/'original'
    new=tmp/'changes'
    shutil.copytree(skill/'examples/revised',src)
    shutil.copytree(src,new)
    f=new/'detail.tex'
    t=f.read_text(encoding='utf-8')
    altered=t.replace('x_i - b','x_i + b').replace('12 & 10','10 & 12')+'\n'
    f.write_text(altered,encoding='utf-8')
    (new/'unused.tex').write_text('x_i - b\n',encoding='utf-8')
    def check(name,flags=(),code=0):
        out=tmp/name
        use='none' if name=='masked' else engine
        a=[sys.executable,'-B',str(skill/'scripts/texcheck.py'),str(new/'main.tex'),str(out),
           '--before',str(src),'--engine',use,*flags]
        ret=subprocess.run(a,capture_output=True,text=True,timeout=150)
        if strict:
            assert ret.returncode==code,(ret.stdout,ret.stderr)
        load=lambda p:json.loads(p.read_text(encoding='utf8'))
        report=load(out/'build.json')
        ledger=out/'science_changes.json'
        rows=load(ledger)['changes'] if ledger.exists() else []
        if strict and use!='none': assert report['compiled']
        return rows,report
    changes,report=check('drift')
    print(json.dumps(dict(compiled=report['compiled'],state=report['status'],changes=len(changes),
                     kinds=[z['kind'] for z in changes],locations=[z['key'] for z in changes])))
    if not strict: return
    assert sorted(z['kind'] for z in changes)==['cell','cell','math']
    assert all(z['before']['line'] and z['after']['line'] for z in changes)
    assert report['science_review']['pending']==3
    if engine!='none': assert report['status']=='compiled_needs_review'
    rules=tmp/'check.json'
    rules.write_text(json.dumps([{'id':'offset','literal':'x_i - b','basis':'instrument card'},
                                 {'id':'unused','file':'unused.tex','literal':'x_i - b'}]),encoding='utf-8')
    f.write_text(altered+r'\verb|x_i - b|'+'\n',encoding='utf8')
    _,bad=check('masked',['--checks',str(rules)],2)
    assert all(not x['ok'] for x in bad['static']['requirements'].values())
    f.write_text(altered,encoding='utf8')
    accepted=tmp/'review.json'
    accepted.write_text(json.dumps([{'id':changes[0]['id'],'basis':'Change verified against the synthetic brief.'}]),encoding='utf-8')
    _,partial=check('one',['--review',str(accepted)])
    assert partial['science_review']['pending']==2
    f.write_text(altered.replace('x_i + b','x_i - b^i').replace('10 & 12','9 & 14'),encoding='utf8')
    _,repeat=check('expired',['--review',str(accepted)])
    assert repeat['science_review']['pending']==3
    f.write_text(t.replace('x_i - b',r'x_i\,-\,b').replace('{lrr}','{lcc}')+'\n% $x+3$\n',encoding='utf8')
    rows,layout=check('spacing')
    assert not rows and layout['science_review']['pending']==0
    print('Verified line anchors, stale approvals, verbatim masking and layout-only changes.')
if __name__=='__main__':
    with tempfile.TemporaryDirectory() as directory:
        run(Path(directory),Path(__file__).resolve().parents[1],True,sys.argv[1] if len(sys.argv)>1 else 'none')
