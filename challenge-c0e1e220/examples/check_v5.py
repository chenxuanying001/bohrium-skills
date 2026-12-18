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

from data_loader import bind_case_dictionary, _lookup_column_dict
def test(tmp):
    src=str(tmp/"observations.sqlite")
    datasets=[dict(source_path=src,table_name=t) for t in ("dry","wet")]
    def bind(fields,extra=None):
        put(tmp/"case.json",{"data_dictionary":{"fields":fields}})
        return bind_case_dictionary(tmp/"case.json",datasets,extra or {})
    def lookup(t,m):
        return _lookup_column_dict("mass",src,t,{},m)
    a=bind([{"column_name":"mass","table":"dry","unit":"g"},
            {"column_name":"mass","table":"wet","unit":"mg"}])
    assert lookup("dry",a)["unit"]=="g" and lookup("wet",a)["unit"]=="mg"
    disputed=bind([{"column_name":"mass","table":"wet","unit":"kg"}],a)
    assert lookup("wet",disputed)["unit"] is None and lookup("wet",disputed)["unit_conflict"]
    assert lookup("dry",disputed)["unit"]=="g"
    assert not bind([{"column_name":"mass","unit":"kg"}])
    assert not bind([{"column_name":"mass","unit":"kg","table":"elsewhere"}])
    print("Same field in two tables, conflicting and unscoped units withheld.")

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        test(Path(tmp))
    print("PASS")
