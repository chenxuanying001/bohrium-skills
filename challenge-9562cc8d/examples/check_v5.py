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
    with sqlite3.connect(ip/"toy.sqlite") as db:
        db.execute("CREATE TABLE samples(id INTEGER PRIMARY KEY,species TEXT, mass_g REAL, length_cm REAL)")
        db.executemany("INSERT INTO samples VALUES(?,?,?,?)",
            [(i,"ABC"[i%3],3+i%3+math.sin(i),5+math.cos(i*.47)) for i in range(1,61)])
    db.close()
    prompt="Compare all continuous variables by species group. Include uncertainty and caption."
    props={"case_id":{"type":"string"},"status":{"type":"string"},"summary":{"type":"string"}}
    put(ip/"case.json",{"case_id":"local-population","dataset":"toy.sqlite","prompt":prompt,
        "output_contract":{"type":"object","properties":props,"required":list(props)}})
    (ip/"task.md").write_text(prompt,encoding="utf8")
    cli="viz_toolkit.py"
    common=["--case",ip/"case.json","--output",out,"--work",w]
    call(cli,"inspect",*common)
    plan=get(w/"analysis_plan.json")
    j=plan["figure_jobs"][0]
    j["sql_override"]="SELECT * FROM samples WHERE (id % 5) <> 0 ORDER BY id"
    plan["figure_jobs"]=[j]
    put(w/"analysis_plan.json",plan)
    call(cli,"run",*common,"--plan",w/"analysis_plan.json")
    st=get(out/"statistical_summary.json")
    assert st["rows_cleaned"]==48 and st["source_population"]["rows_after_cleaning"]==60
    assert st["figures_rendered"][0]["audit_passed"]
    assert all(p["n_analyzed"]==48 for p in st["panels"])
    assert "N_clean=48" in get(out/"result.json")["summary"]
    with (out/"cleaned_data.csv").open(encoding="utf8") as f: assert len(list(csv.DictReader(f)))==48
    print("60 input records, 48 selected; marks, summary, cleaned CSV and figure audit agree.")

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        test(Path(tmp))
    print("PASS")
