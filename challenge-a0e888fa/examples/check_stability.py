"""Run the command-line pipeline on a synthetic long table. No downloads."""
from pathlib import Path
import csv
import json
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CASES = [
    ("C", "-999"), ("C", "-999.0000"), ("C", "-9.99e2"),
    ("C", "−９９９．０００"), ("C", "-9.99×10² mg/L"), ("C", "-999.000 mg/L"),
    ("C", "-8.88e2"), ("C", "-777.000 mg/L"), ("C", "-6.66e2"),
    ("C", "-998.99999"), ("C", "0"), ("C", "ND"), ("C", "<LOD"),
    ("P", "-999.0000"), ("P", "-8.88e2"), ("P", "0.0004"),
]


def experiment(root):
    with tempfile.TemporaryDirectory() as temp:
        d = Path(temp)
        inp, work, out = d/"input", d/"work", d/"output"
        inp.mkdir()
        case = inp/"case.json"
        case.write_text(json.dumps({"case_id":"scalar-codes", "dataset":"data.csv",
                         "output_contract":{"required":["case_id","status"]}}), encoding="utf8")
        with (inp/"data.csv").open("w", encoding="utf8", newline="") as fd:
            writer = csv.writer(fd)
            writer.writerow(["site","metric","value","unit"])
            for i, (metric, value) in enumerate(CASES):
                writer.writerow([f"S{i}", metric, value, "mg/L"])
        numeric = {"target_unit":"mg/L","decimal_places":3}
        opts = {"settings":{"primary_key":["site","metric"]},"columns":{
            "site":{"type":"string"},"metric":{"type":"string"},"unit":{"type":"string"},
            "value":{"type":"numeric","unit_column":"unit","metric_by":"metric","metric_rules":{
                "C":dict(numeric,invalid_tokens=["-888"],not_detected_tokens=["-777"],missing_tokens=["-666"]),
                "P":dict(numeric,disable_negative_sentinels=True)}}}}
        def call(cmd,*extra):
            proc = subprocess.run([sys.executable,"-B",root/"scripts/data_toolkit.py",cmd,
                                   "--case",case,"--work",work,"--output",out,*extra],
                                  capture_output=True,encoding="utf8",errors="replace")
            if proc.returncode:
                raise AssertionError(proc.stdout[-500:] + proc.stderr[-300:])
        call("run")
        spec = work/"overlay.json"
        spec.write_text(json.dumps(opts), encoding="utf8")
        call("clean","--spec",work/"cleaning_spec.json","--overlay",spec)
        def cells(filename,key):
            with (out/filename).open(encoding="utf-8-sig",newline="") as fd:
                rows = {r["site"]:r[key] for r in csv.DictReader(fd)}
                return [rows[f"S{i}"] for i in range(len(CASES))]
        ledger = [json.loads(x) for x in (out/"cell_provenance_ledger.jsonl").read_text(encoding="utf8").splitlines()]
        traced = sorted(r["raw_value"] for r in ledger if r["column"] == "value" and
                        any(x.startswith("numeric_code_equivalence:") for x in r["faults_detected"]))
        return {"values":cells("cleaned_data.csv","value"),"status":cells("cleaned_data_annotated.csv","value__status"),
                "trace":traced}


if __name__ == "__main__":
    result = experiment(ROOT)
    assert result["values"] == [""]*9 + ["-999.000","0.000","","","-999.000","-888.000","0.000"], result
    assert result["status"][:9] == ["missing_entry"]*6 + ["invalid_fault","not_detected","missing_entry"], result
    assert result["trace"] == sorted(value for _,value in CASES[1:9]), result
    sys.path.insert(0,str(ROOT/"scripts"))
    from ingest_profiler import classify_cell_token
    assert classify_cell_token("-999.0000",is_identifier=True)["category"] != "missing_entry"
    assert classify_cell_token("-999.0000",numeric_codes=False)["category"] == "valid_numeric"
    assert classify_cell_token("-999.00000000000000000001")["category"] == "valid_numeric"
    assert classify_cell_token("-999.00 ± 0.5")["category"] != "missing_entry"
    assert classify_cell_token("<-999.0000")["category"] == "below_detection_limit"
    print("PASS 16 rows, 8 equivalent codes traced, 5 boundary checks")
