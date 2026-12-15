"""Synthetic regression test for per-metric long tables; creates no files in the Skill folder."""
import json, sys, csv, subprocess as sp, tempfile
from pathlib import Path
def test(root,base):
    ip=base/'input'
    ip.mkdir(parents=True,exist_ok=True)
    work,out=base/'work',base/'output'
    (ip/'case.json').write_text('{"case_id":"synthetic-units","dataset":"table.csv","output_contract":{"required":["case_id","status"]}}',encoding='utf-8')
    (ip/'table.csv').write_text('''site,metric,value,unit
A,T,32,°F
A,C,2000,µg/L
B,T,310.15,K
B,C,35,mg/L
C,T,0,°C
C,C,<LOD,mg/L
D,X,6,mg/L
D,C,8,
E,C,ND,mg/L
F,C,-999,mg/L
''',encoding='utf-8')
    cfg={"settings":{"primary_key":["site","metric"],"normalize_pk_case":"preserve"},"columns":{
        "site":{"type":"string"},"metric":{"type":"string"},"unit":{"type":"string"},
        "value":{"type":"numeric","unit_column":"unit","metric_by":"metric","metric_rules":{
            "T":{"target_unit":"°C","decimal_places":2,"min_value":-60,"max_value":80},
            "C":{"target_unit":"mg/L","decimal_places":3,"min_value":0,"max_value":20,"lod":"0.005","qc_violation_policy":"nullify_invalid"}
        }}
    }}
    def go(op,extra=(),expected=True):
        cmd=[sys.executable,'-B',str(root/'scripts/data_toolkit.py'),op,'--case',str(ip/'case.json'),'--work',str(work)]
        if op!="preflight":cmd+=['--output',str(out)]
        p=sp.run([*cmd,*map(str,extra)],stdout=sp.PIPE,stderr=sp.STDOUT,text=True,encoding='utf-8',errors='replace')
        (base/(op+'.log')).write_text(p.stdout,encoding='utf-8')
        assert (p.returncode==0)==expected,p.stdout[-1500:]
    go('run')
    ov=work/'cleaning_overlay.json'; ov.write_text(json.dumps(cfg),encoding='utf-8')
    opts=['--spec',work/'cleaning_spec.json','--overlay',ov]
    go('preflight',opts)
    go('clean',opts)
    with (out/'cleaned_data.csv').open(encoding='utf-8-sig') as f:
        records=list(csv.DictReader(f))
    lookup={(r['site'],r['metric']):r for r in records}
    assert len(records)==len(lookup)==10,records
    for k,val in {'AT':'0.00','AC':'2.000','BT':'37.00','BC':'','CT':'0.00','CC':'','DX':'','DC':'','EC':'','FC':''}.items():
        assert lookup[tuple(k)]['value']==val,(k,lookup[tuple(k)],val)
    assert lookup['A','C']['unit']=='mg/L' and lookup['B','T']['unit']=='°C'
    report=json.loads((out/'quality_report.json').read_text(encoding='utf-8-sig'))
    by=report['columns']['value']['detail_by_metric']
    assert by['C']['detail_rows']==6 and by['T']['detail_rows']==3 and by['X']['detail_rows']==1
    for k,v in {'valid':1,'invalid_fault':2,'below_detection_limit':1,'missing_entry':1,'not_detected':1}.items():
        assert by['C']['status_counts'][k]==v,by
    assert by['T']['status_counts']['true_zero']==1
    assert by['T']['observed_max']=='37.00' or float(by['T']['observed_max'])==37
    cfg['columns']['value']['metric_rules']['C']['min_value']=200
    ov.write_text(json.dumps(cfg),encoding='utf8')
    go('preflight',opts,False)
    print("PASS: 10 synthetic records; 2 quantities, unknown metric, absent source unit, invalid bounds, zero vs censor vs missing")
if __name__=='__main__':
    with tempfile.TemporaryDirectory() as tmp:
        test(Path(__file__).resolve().parents[1],Path(tmp))
