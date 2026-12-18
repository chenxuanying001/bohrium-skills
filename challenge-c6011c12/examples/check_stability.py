"""Run the ordinary three-panel build, then swap two nonblank previews and invalidate a style."""
from pathlib import Path
import json,sys,tempfile,shutil

def run(root,strict=True):
    import self_benchmark as bench
    from series_consistency_auditor import audit_series
    from PIL import Image
    bench.run_case_1_horizontal_catalysis(root)
    d=root/'case1_catalysis'
    w=d/'work'
    out=d/'output'
    plan=w/'series_plan.json'
    bs=w/'build_summary.json'
    summary=json.loads(bs.read_text(encoding='utf8'))
    first,second=summary['figures'][:2]
    a,b=[out/r['output_png_rel'] for r in (first,second)]
    def status():
        result=audit_series(plan,bs,out)
        return bool(result['passed'])
    original=a.read_bytes(),b.read_bytes()
    assert original[0]!=original[1]
    with Image.open(a) as pa, Image.open(b) as pb:
        assert pa.size==pb.size
    observed={'initial':status()}
    a.write_bytes(original[1])
    b.write_bytes(original[0])
    observed['swapped']=status()
    a.write_bytes(original[0])
    b.write_bytes(original[1])
    im=Image.open(a).convert('RGBA')
    im.save(a,compress_level=1,dpi=(first['png_render']['dpi'],)*2)
    observed['reencoded']=status()
    im.putalpha(0)
    im.save(a)
    observed['invisible']=status()
    a.write_bytes(original[0])
    style=Path(summary['style_config_path'])
    data=style.read_bytes()
    style.write_text('{}',encoding='utf8')
    observed['missing_style_rules']=status()
    style.write_bytes(data)
    observed['restored']=status()
    print(json.dumps(observed))
    if strict:
        assert observed=={'initial':True,'swapped':False,'reencoded':True,'invisible':False,
                          'missing_style_rules':False,'restored':True}
        assert len(summary['delivery_pairs']['panels'])==3
        assert all(x['id'] and x['png']['pixels'] for x in summary['delivery_pairs']['panels'])
if __name__=='__main__':
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
    with tempfile.TemporaryDirectory() as d:
        run(Path(d))
