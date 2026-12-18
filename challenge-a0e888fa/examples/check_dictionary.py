"""Round-trip a synthetic long table and dictionary, then test a bad QC unit."""
import csv
import json
import subprocess
import sys
import tempfile
from pathlib import Path


def trial(root):
    with tempfile.TemporaryDirectory() as scratch:
        d = Path(scratch)
        src, w, out = d/"input", d/"work", d/"output"
        src.mkdir()
        case = src/"case.json"
        case.write_text(json.dumps({"case_id":"dict-example","dataset":"observations.csv",
            "workorder":{"primary_key":["site","metric"]},
            "output_contract":{"required":["case_id","status"]}}), encoding="utf8")
        (src/"observations.csv").write_text("""site,metric,value,unit
A,T,32,°F
A,C,2000,µg/L
B,T,212,°F
B,C,2000.1,µg/L
C,C,-8.88e2,mg/L
D,C,0,mg/L
E,X,5,mg/L
""", encoding="utf8")
        (src/"dictionary.csv").write_text("""metric,target_unit,max_value,decimal_places,qc_violation_policy,invalid_tokens
T,°C,100,2,nullify_invalid,
C,mg/L,2000 µg/L,3,nullify_invalid,-888
""", encoding="utf8")
        spec = w/"cleaning_spec.json"
        def do(cmd, ok=True):
            args = [sys.executable,"-B",root/"scripts/data_toolkit.py",cmd,"--work",w,"--case",case]
            if cmd != "run":
                args.extend(["--spec",spec])
            if cmd != "preflight":
                args.extend(["--output",out])
            p = subprocess.run(args, capture_output=True, encoding="utf8", errors="replace")
            assert (p.returncode == 0) == ok, (p.stdout, p.stderr)
            return p.stdout
        do("run")
        config = json.loads(spec.read_text(encoding="utf8"))
        do("preflight")
        do("clean")
        with (out/"cleaned_data.csv").open(encoding="utf-8-sig",newline="") as f:
            rows = list(csv.DictReader(f))
        values = {(r["site"],r["metric"]):r["value"] for r in rows}
        print("Published",list(rows[0]),values)
        assert config["draft_metric_binding"]["unresolved"] == ["X"]
        assert set(rows[0]) == {"site","metric","value","unit"}
        assert len(rows) == 7 and values == {("A","T"):"0.00",("A","C"):"2.000",("B","T"):"100.00",
            ("B","C"):"",("C","C"):"",("D","C"):"0.000",("E","X"):""}
        counts = json.loads((out/"quality_report.json").read_text(encoding="utf8"))["columns"]["value"]["detail_by_metric"]
        assert counts["C"]["status_counts"]["invalid_fault"] == 2
        assert counts["X"]["status_counts"]["invalid_fault"] == 1
        config["columns"]["value"]["metric_rules"]["C"]["max_unit"] = "kg"
        spec.write_text(json.dumps(config),encoding="utf8")
        assert "cannot convert max_value" in do("preflight",ok=False)
        print("PASS 7 rows, metric dictionary, exact QC bound before rounding, unknown label and invalid bound unit")


if __name__ == "__main__":
    trial(Path(__file__).resolve().parents[1])
