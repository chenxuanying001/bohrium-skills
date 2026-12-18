"""Audit complete and unavailable group comparisons in one command-line run."""
import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def experiment(root):
    with tempfile.TemporaryDirectory() as temp:
        d = Path(temp)
        inp, work, out = d/"input", d/"work", d/"output"
        inp.mkdir()
        case = inp/"case.json"
        case.write_text(json.dumps({"case_id":"missing-arm","dataset":"data.csv",
            "prompt":"Compare both measurements across batches. Report differences and missingness.",
            "output_contract":{"type":"object","properties":{"case_id":{"type":"string"},"status":{"type":"string"}},
                               "required":["case_id","status"]}}),encoding="utf8")
        with (inp/"data.csv").open("w",encoding="utf8",newline="") as fd:
            writer = csv.writer(fd)
            writer.writerow(["id","batch","length_mm","width_mm"])
            for i in range(36):
                writer.writerow([i+1,"ABC"[i%3],i/7 + i%3,None if i%3==2 or i in (3,7) else i/5 + i%3])
        proc = subprocess.run([sys.executable,"-B",root/"scripts/stats_toolkit.py","run",
                              "--case",case,"--work",work,"--output",out,
                              "--group-col","batch","--features","length_mm,width_mm"],
                              capture_output=True,encoding="utf8",errors="replace")
        if proc.returncode not in (0, 2):
            raise AssertionError(proc.stdout[-600:]+proc.stderr[-360:])
        report = (out/"analysis_report.md").read_text(encoding="utf8")
        dataset = json.loads((out/"statistical_results.json").read_text(encoding="utf8"))["datasets"][0]
        g = {item["target_col"]:item for item in dataset["group_comparisons"]}
        width,length = g["width_mm"],g["length_mm"]
        return {"cli_exit":proc.returncode,"width_status":width["status"], "width_p":width.get("p_value"),
                "width_n":width["n_per_group"], "width_missing":{
                    k:v["n_missing"] for k,v in width["per_group_descriptives"].items()},
                "width_pairs":len(width.get("posthoc_pairwise") or []),
                "planned":width["planned_family_size_m"],"testable":width["testable_family_size_m"],
                "length_pairs":len(length["posthoc_pairwise"]), "length_p":length["p_value"],
                "reported":"Group denominators before testing" in report and "C | 12 | 12 | 0" in report}


if __name__ == "__main__":
    result = experiment(ROOT)
    assert result["cli_exit"] == 2, result  # Required comparison unavailable, keep partial evidence.
    assert result["width_status"] == "unavailable_group_without_finite_response", result
    assert result["width_n"] == {"A":11,"B":11,"C":0}, result
    assert result["width_missing"] == {"A":1,"B":1,"C":12}, result
    assert result["width_p"] is None and result["width_pairs"] == 0, result
    assert (result["planned"],result["testable"],result["length_pairs"]) == (2,1,3), result
    assert result["reported"], result
    sys.path.insert(0,str(ROOT/"scripts"))
    from assumption_and_stats import compare_independent_groups
    import pandas as pd
    records = [("A",2),("A",1),("A",3),("A",None),("B",4),("B",5),("B",8),
               ("B",float("inf")),(None,9),("   ",None)]
    def check(rows):
        frame = pd.DataFrame(rows,columns=["group","value"])
        return compare_independent_groups(frame,"group","value",run_sensitivity=False)
    for rows in (records,list(reversed(records))):
        valid = check(rows)
        assert valid["status"] == "ok" and abs(valid["p_value"]-0.1) < 1e-12
        counts = valid["group_accounting"]
        assert counts["n_input"] == 10 and counts["n_group_missing"] == 2
        assert counts["n_response_missing_or_nonfinite_in_assigned"] == 2 and counts["n_valid"] == 6
        assert all(x == {"n_total":4,"n_valid":3,"n_missing":1} for x in counts["by_group"].values())
    assert check(records+[("C",6)])["status"] == "insufficient_within_group_sample_size"
    assert check(records+[("C","unreadable")])["groups_without_finite_response"] == ["C"]
    assert check([(None,3),(" ",5)])["status"] == "skipped_fewer_than_2_groups"
    print("PASS 36 rows, 2 planned tests, 1 estimable, 3 valid contrasts, 5 stress cases")
