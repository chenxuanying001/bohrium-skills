"""Offline end-to-end correlation audit. Synthetic rows contain a constant after filtering."""
import csv,math,json,sys,tempfile,subprocess,sqlite3
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
def load(p):
    return json.loads(p.read_text(encoding="utf8"))
def dump(p,v):
    p.write_text(json.dumps(v,ensure_ascii=False),encoding="utf8")
def probe(root):
    ip=root/"in";out=root/"out";work=root/"work"
    ip.mkdir();out.mkdir();work.mkdir()
    with sqlite3.connect(ip/"sample.sqlite") as db:
        db.execute("CREATE TABLE samples(id INTEGER PRIMARY KEY, mass REAL, length REAL, strength REAL)")
        db.executemany("INSERT INTO samples VALUES(?,?,?,?)",[
          (j,9.7 if j<=22 else 7+math.sin(j),None if j>22 else 3+j/20+math.sin(j*.41)/8,
           8+j/50+math.sin(j*.41)/13) for j in range(1,46)])
    db.close()
    msg="Compare all continuous variables in a correlation heatmap. Include uncertainty and a caption."
    props={"case_id":{"type":"string"},"status":{"type":"string"},"summary":{"type":"string"}}
    case=ip/"case.json"
    dump(case,{"case_id":"masked","dataset":"sample.sqlite","prompt":msg,
               "output_contract":{"type":"object","properties":props,"required":list(props)}})
    (ip/"task.md").write_text(msg,encoding="utf8")
    def call(*commands):
        cmd=[sys.executable,"-B",ROOT/"scripts"/"viz_toolkit.py",*commands,"--case",case,"--output",out,"--work",work]
        p=subprocess.run(cmd,capture_output=True,encoding="utf8",errors="replace",timeout=400)
        if p.returncode:
            raise RuntimeError(p.stderr[-420:]+p.stdout[-460:])
    call("inspect")
    plan=load(work/"analysis_plan.json")
    j=plan["figure_jobs"][0]
    j.update({"intent":"correlation","chart_type":"annotated_correlation_heatmap","figure_stem":"figure_main",
              "required_features":["mass","length","strength"],"journal_preset":"double_col"})
    plan["figure_jobs"]=[j]
    dump(work/"analysis_plan.json",plan)
    call("run","--plan",work/"analysis_plan.json")
    summary=load(out/"statistical_summary.json")
    panel=summary["panels"][0]
    idx=summary["panel_row_index"][0]
    return {"cols":panel["columns"],"n":panel["n_analyzed"],"matrix":panel["corr_matrix"],
            "family":panel["holm_family_size"],"index_n":idx.get("complete_n"),
            "audit":summary["figures_rendered"][0]["audit_passed"]}


def main():
    sys.path.insert(0, str(ROOT/"scripts"))
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        result = probe(root)
        assert result["audit"] and result["family"] == 1
        assert result["index_n"] == result["n"] == 22
        assert result["matrix"][0] == [None, None, None]
        assert abs(result["matrix"][1][2] - .900621) < 1e-6
        out = root/"out"
        idx = load(out/"statistical_summary.json")["panel_row_index"][0]
        assert idx["complete_records"] == [[1,22]]
        assert idx["excluded_records"] == [[23,45]]
        assert [r["estimable"] for r in idx["pairs"]] == [False,False,True]
        assert "NA indicates" in (out/"figure_caption.md").read_text(encoding="utf8")
        import xml.etree.ElementTree as ET
        assert "NA" in "".join(ET.parse(out/"figure_main.svg").getroot().itertext())
        from figure_auditor import reconcile_data_fidelity
        from copy import deepcopy
        data = load(out/"plot_manifest.json")
        assert reconcile_data_fidelity(data)["passed"]
        for key, i, j, value in [("corr_matrix", 0, 1, 0.0), ("p_holm_matrix", 1, 2, .25)]:
            changed = deepcopy(data)
            changed["panels"][0][key][i][j] = value
            assert not reconcile_data_fidelity(changed)["passed"], key
        print(json.dumps(result))
        print("PASS: NA appears in SVG and caption. False zero and edited Holm probability detected.")


if __name__ == "__main__":
    main()
