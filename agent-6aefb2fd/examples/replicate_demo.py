"""Run a reproducible fictitious enzyme assay end to end. No network or input files needed."""
from pathlib import Path
import tempfile, json, subprocess, sys, csv, math

ENGINE = Path(__file__).resolve().parents[1] / "scripts" / "pipeline_toolkit.py"

def demo(root):
    inp, work, out = [root/x for x in ("in","work","out")]
    for dest in (inp,work,out):
        dest.mkdir(parents=True,exist_ok=False)
    table=inp/"enzyme_rates.tsv"
    values=[14.2,15.1,15.1,-3.2,13.8,14.9,24.6,25.4,23.9,26.1,-999]
    ids=[1,2,2,3,4,5,6,7,8,9,10]
    with table.open('w',encoding='utf8',newline='') as fh:
        rows=csv.writer(fh,delimiter='\t')
        rows.writerow(['sample_id','buffer_group','rate_raw','reference_mv'])
        for i,y in zip(ids,values):
            rows.writerow([f'{i:03}','low' if i<=5 else 'high',y,-999 if i==1 else 2*i])
    spec = {"case_id":"synthetic-enzyme", "data_path":str(table.resolve()), "data_dictionary":{"fields":[
        {"column_name":"sample_id","role":"id"},
        {"column_name":"buffer_group","role":"group"},
        {"column_name":"rate_raw","canonical_name":"rate","type":"float","unit":"umol/min","min_valid":0,"missing_codes":[-999]}
    ]},"output_contract":{"type":"object","additionalProperties":False,"required":["case_id","status","summary","cleaned_n"],
        "properties":{"case_id":{"type":"string"},"status":{"enum":["success","partial","failed"]},"summary":{"type":"string"},"cleaned_n":{"type":"integer"}}}}
    case=inp/'case.json'
    case.write_text(json.dumps(spec),encoding='utf8')
    def call(*args):
        task=[sys.executable,str(ENGINE),*args,'--case',str(case),'--work',str(work),'--output',str(out)]
        return json.loads(subprocess.check_output(task))
    def read(filename):
        return json.loads((out/filename).read_text(encoding='utf8'))
    assert call("inspect")["plan_proposal"]["group_column"]=="buffer_group"
    call("run","--require-complete-answers")
    with (out/'cleaned_dataset.csv').open(encoding='utf-8-sig',newline='') as f:
        cleaned=list(csv.DictReader(f))
    assert len(cleaned)==9 and cleaned[0]['sample_id']=='001'
    assert float(cleaned[0]['reference_mv'])==-999 and cleaned[-1]['rate']==''
    comp=next(x for x in read("pipeline_ledger.json")["stage3_statistics"]["group_comparisons"] if x["feature"]=="rate")
    assert comp["included_group_counts"]=={'low':4,'high':4}
    assert comp["valid_n"]==8 and math.isclose(comp["raw_p"],2/70,abs_tol=1e-8)
    assert read("result.json")["cleaned_n"]==9
    call("verify","--require-complete-answers")
    (work/"analysis_plan.json").write_text(json.dumps({"required_columns":["rate"]}),encoding='utf8')
    again=call("run","--require-complete-answers")
    assert again['stages'][0]['resumed_from_checkpoint'] and not again['stages'][1]['resumed_from_checkpoint']
    assert read("result.json")["cleaned_n"]==8
    call("verify","--require-complete-answers")
    print("PASS: 11 raw -> 9 retained -> 8 tested; p=2/70. After requiring rate: 8 retained; Stage 1 reused.")

if __name__=='__main__':
    if len(sys.argv)>1:
        demo(Path(sys.argv[1]).resolve())
    else:
        with tempfile.TemporaryDirectory() as tmp:
            demo(Path(tmp))

