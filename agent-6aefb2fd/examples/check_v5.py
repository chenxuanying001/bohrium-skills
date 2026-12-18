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

from stats_engine import ols_regression_with_diagnostics
from consistency_verifier import _verify_cv_replay
import pandas as pd
def test(tmp):
    rows=[]
    for i in range(12):
        for d in (2,9,31):
            rows.append([len(rows)+50,10+i/1000000,d,0.15*i+3*math.log(d)+0.06*(i%4)])
    df=pd.DataFrame(rows,columns=["_orig_row_index","amount","age_days","response"])
    df.to_csv(tmp/"clean.csv",index=False)
    def analyze(d):
        return ols_regression_with_diagnostics(d,"response",["amount","age_days"],strata_age_col="age_days")
    reg=analyze(df)
    r=_verify_cv_replay(reg,tmp/"clean.csv")
    assert r["distinct_groups"]==12 and r["held_out_n"]==36 and len(r["models_replayed"])==2
    bad=copy.deepcopy(reg)
    bad["model_comparison"]["models"][0]["held_out_predictions"][0]+=0.5
    try:_verify_cv_replay(bad,tmp/"clean.csv")
    except ValueError:pass
    else:raise AssertionError("Changed prediction accepted")
    assert analyze(df[df.age_days!=31])["model_comparison"]["selected_best_cv_model"] is None
    d=df.copy()
    d["age_days"]=[2]*30+[9,31,9,2,2,2]
    assert all(m["held_out_cv_rmse"] is None for m in analyze(d)["model_comparison"]["models"])
    aux=df.rename(columns={"age_days":"dosage"})
    assert ols_regression_with_diagnostics(aux,"response",["dosage","amount"])["model_comparison"] is None
    print("12 distinct compositions, full row replay, deliberate edit, 2 levels, lost fold rank and substring guard")

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        test(Path(tmp))
    print("PASS")
