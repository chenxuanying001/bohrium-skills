"""Offline exercise using synthetic material only. No external access."""
import csv,json,sys,tempfile,subprocess,math
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]

def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))
def dump(path,obj):
    path.write_text(json.dumps(obj,ensure_ascii=False),encoding="utf-8")
def probe(root):
    ip=root/"in";out=root/"out";work=root/"work"
    ip.mkdir();out.mkdir();work.mkdir()
    table=ip/"monitor.tsv"
    with table.open("w",newline="",encoding="utf8") as f:
        w=csv.writer(f,delimiter="\t")
        w.writerow(["sample_id","site","mass","signal"])
        for j in range(1,31):
            w.writerow([str(j).zfill(3),"east" if j%2 else "west",
                        "" if j in (7,18,21) else (j%6+math.sin(j)+9),10+math.cos(j*.7)])
    case=ip/"case.json"
    data={"case_id":"monitor","data_path":str(table.resolve()),"data_dictionary":{"fields":[
       {"column_name":"sample_id","role":"id"},{"column_name":"site","role":"group"},
       {"column_name":"mass","type":"float","unit":"g"},{"column_name":"signal","type":"float","unit":"mV"}]},
      "output_contract":{"type":"object","additionalProperties":False,"required":["case_id","status","summary","cleaned_n"],
      "properties":{"case_id":{"type":"string"},"status":{"enum":["success","partial","failed"]},
                    "summary":{"type":"string"},"cleaned_n":{"type":"integer"}}}}
    dump(case,data)
    def call(*commands):
        cmd=[sys.executable,"-B",ROOT/"scripts"/"pipeline_toolkit.py",*commands,"--case",case,"--output",out,"--work",work]
        p=subprocess.run(cmd,capture_output=True,encoding="utf8",errors="replace",timeout=400)
        if p.returncode:
            raise RuntimeError(p.stderr[-320:]+p.stdout[-420:])
        return json.loads(p.stdout)
    call("run","--require-complete-answers")
    doc=load(out/"pipeline_ledger.json")
    report=(out/"analysis_report.md").read_text(encoding="utf8")
    import consistency_verifier as cv
    def verify():
        return cv.verify_pipeline_consistency(work,out,case_path=case)
    first=verify()
    desc=doc["stage3_statistics"]["descriptives"]["mass"]
    result={"initial":first["complete_and_verified"],"report_embeds":report.count("!["),
            "reported_n":desc["n"],"cleaned":load(out/"result.json")["cleaned_n"]}
    desc["mean"]+=100
    ledger=out/"pipeline_ledger.json"
    original=ledger.read_bytes()
    dump(ledger,doc)
    altered=verify()
    result["bad_ledger_accepted"]=altered["complete_and_verified"]
    result["replay"]=first["checks"].get("descriptive_csv_replay",{})
    ledger.write_bytes(original)
    return result


def main():
    sys.path.insert(0, str(ROOT/"scripts"))
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        result = probe(root)
        assert result["initial"] and not result["bad_ledger_accepted"]
        assert result["cleaned"] == 30 and result["reported_n"] == 27
        replay = result["replay"]
        assert replay["passed"] and replay["previews"] == result["report_embeds"] > 0
        assert replay["rows"] == 30 and replay["estimates"] == 22
        out = root/"out"
        from csv_replay import verify_table
        doc = load(out/"pipeline_ledger.json")
        table = out/"descriptive_replay.csv"
        with table.open(encoding="utf8", newline="") as f:
            rows = {r["feature"]: r for r in csv.DictReader(f)}
        assert rows["mass"]["unit"] == "g" and rows["mass"]["missing_n"] == "3"
        assert rows["signal"]["n"] == "30"
        for file, old, new in [(table, b"mass,g,27", b"mass,g,30"),
                               (out/"analysis_report.md", b"![", b"[")]:
            data = file.read_bytes()
            assert old in data
            file.write_bytes(data.replace(old, new, 1))
            try:
                verify_table(out, doc["stage3_statistics"], doc["stage4_plots"])
            except ValueError:
                pass
            else:
                raise AssertionError("Altered product passed: "+file.name)
            finally:
                file.write_bytes(data)
        print(json.dumps(result, ensure_ascii=False))
        print("PASS: ledger mean, count in CSV and removed preview all detected.")


if __name__ == "__main__":
    main()
