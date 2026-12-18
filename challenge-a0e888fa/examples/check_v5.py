"""Reproducible local regression on invented inputs. No remote services."""
import sys, json, tempfile, copy, csv, math, subprocess, sqlite3
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
S=ROOT/"scripts"
sys.path.insert(0,str(S))
def get(p):
    return json.loads(p.read_text(encoding="utf8"))
def put(p,v):
    p.write_text(json.dumps(v,ensure_ascii=False),encoding="utf8")
def call(sc,*args,ok=True):
    p=subprocess.run([sys.executable,"-B",S/sc,*args],capture_output=True,encoding="utf8",errors="replace")
    if (p.returncode==0)!=ok:
        raise AssertionError((p.returncode,p.stdout[-500:],p.stderr[-480:]))
    return p

def test(tmp):
    ip=tmp/"input";ip.mkdir()
    out,w=tmp/"output",tmp/"work"
    put(ip/"case.json",{"case_id":"local-units","dataset":"data.csv","output_contract":{"required":["case_id","status"]}})
    examples=[("A","T","３２","℉","0.00"),("A","C","２５００","㎍／Ｌ","2.500"),
              ("B","T","２１２℉","","100.00"),("B","C","2 ㎎／Ｌ","","2.000"),
              ("C","C","2 µg/L","mg/L",""),("D","C","0","mg/L","0.000"),
              ("E","C","ND","mg/L",""),("F","C","<LOD","mg/L",""),
              ("G","C","10.0003","mg/L",""),("H","C","-999","mg/L",""),
              ("I","C","0.0004","mg/L","0.000")]
    with (ip/"data.csv").open("w",encoding="utf-8",newline="") as fh:
        z=csv.writer(fh);z.writerow(["site","metric","value","unit"])
        z.writerows(x[:4] for x in examples)
    opts={"settings":{"primary_key":["site","metric"]},"columns":{
        "metric":{"type":"string"},"unit":{"type":"string"},"site":{"type":"string"},
        "value":{"type":"numeric","unit_column":"unit","metric_by":"metric","metric_rules":{
            "T":{"target_unit":"°C","decimal_places":2},"C":{"target_unit":"mg/L","decimal_places":3,
                 "max_value":10,"qc_violation_policy":"nullify_invalid"}}}}}
    cli="data_toolkit.py";args=["--case",ip/"case.json","--work",w,"--output",out]
    call(cli,"run",*args)
    p=w/"overlay.json";put(p,opts)
    args+=["--spec",w/"cleaning_spec.json","--overlay",p]
    call(cli,"clean",*args)
    with (out/"cleaned_data.csv").open(encoding="utf-8-sig",newline="") as fh:
        cleaned={(r["site"],r["metric"]):r["value"] for r in csv.DictReader(fh)}
    assert cleaned=={(s,m):z for s,m,_,_,z in examples},cleaned
    qc=get(out/"quality_report.json")["columns"]["value"]["detail_by_metric"]
    assert qc["T"]["zero_audit"]["exact_after_affine"]==1
    assert qc["C"]["zero_audit"]=={"input_zero":1,"exact_after_affine":0,"display_rounding":1}
    before=(out/"cleaned_data.csv").read_bytes()
    opts["settings"]["primary_key"]=["site"];put(p,opts)
    fail=call(cli,"clean",*args,ok=False)
    assert "Ambiguous primary_key" in fail.stdout+fail.stderr
    assert before==(out/"cleaned_data.csv").read_bytes()
    print("11 records, 3 sources of zero, conflicting units, incomplete composite key, previous good table unchanged.")

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        test(Path(tmp))
    print("PASS")
