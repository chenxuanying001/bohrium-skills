"""Offline synthetic manuscripts. Optional argument: a fresh directory for inspection."""
from pathlib import Path
from tempfile import TemporaryDirectory
from copy import deepcopy
import contextlib,io,json,sys,csv
here=Path(__file__).resolve().parent
sys.path.insert(0,str(here.parent/"scripts"))
import folio

def run(root,label,p,body):
    w=root/"work"
    d=root/label
    plan=root/(label+".json")
    folio.save(plan,p)
    with contextlib.redirect_stdout(io.StringIO()):
        build(folio.Audit(w,plan,d))
    audit=folio.load(d/"audit.json")
    text=(d/body).read_text(encoding="utf-8")
    for name,digest in audit["artifact_sha256"].items():
        assert folio.sha((d/name).read_bytes())==digest
    return text,audit,d

from argument import build

def check(root):
    mini=root/"compact-demo"
    with contextlib.redirect_stdout(io.StringIO()):
        folio.inventory(here/"input",mini/"work")
    text,a,_=run(mini,"compact",folio.load(here/"compact.json"),"manuscript.md")
    assert text and a["state"]=="checked",a["flags"]
    src=root/"input"
    src.mkdir(parents=True)
    folio.save(src/"a.txt","Liu | Static calibration | Example Optics | 2021\nBench calibration used dry air only. Median error was 2 mm.\n")
    folio.save(src/"b.txt","Ortiz | Outdoor calibration | Example Sensors | 2023\nField calibration used humid air only. Median error was 6 mm.\n")
    folio.save(src/"c.txt","Protocol. We calibrated the same probe on a bench in dry and humid air.\nTable 2. Median error on the bench was 2 mm in dry air and 4 mm in humid air.\n")
    with contextlib.redirect_stdout(io.StringIO()):
        folio.inventory(src,root/"work")
    for en in [True,False]:
        def l(english,zh):
            return english if en else zh
        axis=l("humidity","湿度")
        site=l("setting","场地")
        metric=l("median error","误差中位数")
        rows=[
          dict(catalog="S00001",route=l("bench","台架标定"),conditions={site:l("bench","台架"),axis:l("dry","干燥"),metric:"2 mm"},
               sentence=l("On the bench, calibration yielded a median error of {median error} in {humidity} air alone","台架标定仅在{湿度}空气中进行，误差中位数为 {误差中位数}"),limitation=l("dry air only","未覆盖潮湿条件"),refs="S00002"),
          dict(catalog="S00003",route=l("field","现场标定"),conditions={site:l("field","现场"),axis:l("humid","潮湿"),metric:"6 mm"},
               sentence=l("The field study reported a median error of {median error} but covered only {humidity} conditions","现场标定得到的误差中位数为 {误差中位数}，但只覆盖{湿度}条件"),limitation=l("humid air only","未覆盖干燥条件"),refs="S00004")]
        outcome=dict(text=l("On the bench, the median error was 2 mm in dry air and 4 mm in humid air (Table 2)","台架条件下，干燥与潮湿空气中的误差中位数分别为 2 mm 和 4 mm（表 2）"),location="Table 2",refs="S00006")
        response=dict(stage="performed",verification="Protocol",own="S00005",result=outcome,
                      action=l("calibrated the same probe on a bench in both dry and humid air","在同一台架上分别用干燥和潮湿空气标定同一探头"))
        g=dict(axis=axis,studies=rows,context=l("Interpreting probe calibration errors requires distinguishing humidity from the measurement setting","判断探头标定误差是否受湿度影响，需要区分空气湿度与测量场地的作用"),
               question=l("Does the error also vary with humidity on a fixed bench","固定台架后，误差是否仍随湿度而变"),direct_question=True,
               reasoning=l("The change in setting prevents attributing the error difference to humidity alone","场地与湿度同时改变，误差差值不能单独归因于湿度"),
               requires_difference=[axis,site],response=response)
        p=dict(language=l("en","zh"),comparisons=[g])
        tag=p["language"]
        text,a,d=run(root,tag,p,"manuscript.md")
        assert a["state"]=="checked",a["flags"]
        assert text.count("## ")==4 and ("[1, 2]" in text) and "4 mm" in text and "6 mm" in text
        assert l("humidity on a fixed bench?","误差是否仍随湿度而变？") in text
        assert "Liu (2021)" in (d/"sources.md").read_text(encoding="utf-8")
        with (d/"claim_evidence.csv").open(encoding="utf-8-sig",newline="") as f:
            evidence=list(csv.DictReader(f))
        assert [(r["source"],r["file"]) for r in evidence if r["stage"]=="observed"]==[("S00006","c.txt")]
        assert all(r["text"] in text for r in evidence)
        # The same number set can describe opposite results or a different table.
        expanded=folio.load(root/"work/expanded_argument.json")
        for defect,old,new,field in [
            ("order-error",l("2 mm in dry air and 4 mm","2 mm 和 4 mm"),l("4 mm in dry air and 2 mm","4 mm 和 2 mm"),"check_condition_order"),
            ("unit","mm","cm","quantity_or_unit"),
            ("table",l("Table 2","表 2"),l("Table 4","表 4"),"locator")]:
            q=deepcopy(p)
            rec=q["comparisons"][0]["response"]["result"]
            rec["text"]=rec["text"].replace(old,new)
            if defect=="table":
                rec["location"]="Table 4"
            prose,a,_=run(root,tag+"-"+defect,q,"manuscript.md")
            assert rec["text"] not in prose and response["action"] in prose
            assert any(v["code"]=="verify_result_against_record" and field in str(v) for v in a["flags"])
            replay=deepcopy(expanded)
            replay["claims"][-1]["text"]=rec["text"]
            _,a,revised=run(root,tag+"-replay-"+defect,replay,"manuscript.md")
            assert a["state"]=="partial" and a["errors"]>0
            import subprocess
            case=root/"case.json"
            draft=root/"draft.json"
            folio.save(case,{"case_id":"021","output_contract":{"type":"object","required":["case_id","status","answer"],
                        "properties":{name:{"type":"string"} for name in ("case_id","status","answer")}}})
            for state,exit_code in (("completed",2),("partial",0)):
                folio.save(draft,{"case_id":"021","status":state,"answer":(revised/"manuscript.md").read_text(encoding="utf8")})
                call=subprocess.run([sys.executable,"-B",str(here.parent/"scripts/deliver.py"),"final",case,revised,draft],
                                     capture_output=True,encoding="utf8",errors="replace",timeout=40)
                assert call.returncode==exit_code,(call.stderr,call.stdout)
                if state=="completed":assert "Unresolved errors" in call.stderr
            assert any(v["code"]=="verify_result_against_record" for v in a["flags"])
        q=deepcopy(p)
        q["comparisons"][0]["response"]["result"]["refs"]=["S00005","S00006"]
        prose,a,_=run(root,tag+"-mixed",q,"manuscript.md")
        assert "4 mm" not in prose and response["action"] in prose
        state=deepcopy(p)
        reply=state["comparisons"][0]["response"]
        reply.update(stage="planned",action=l("calibrate the same probe on a bench in dry and humid air","在同一台架上比较干燥与潮湿空气中的探头误差"))
        planned,a,_=run(root,tag+"-plan",state,"manuscript.md")
        assert "4 mm" not in planned and l("We plan to","本文拟") in planned
        q=deepcopy(p)
        q["comparisons"][0]["response"]["result"]["refs"]="S00005"
        prose,_,_=run(root,tag+"-wrong-source",q,"manuscript.md")
        assert "4 mm" not in prose
        q=deepcopy(p)
        q["comparisons"][0]["studies"][1]["conditions"][axis]=None
        prose,_,_=run(root,tag+"-missing",q,"manuscript.md")
        assert g["reasoning"] not in prose and "None" not in prose
        q=deepcopy(p)
        q["comparisons"][0]["studies"].reverse()
        prose,a,_=run(root,tag+"-order",q,"manuscript.md")
        assert a["state"]=="checked" and prose.index("6 mm")<prose.index("2 mm")

if __name__=="__main__":
    if len(sys.argv)>1:
        check(Path(sys.argv[1]))
    else:
        with TemporaryDirectory() as t:
            check(Path(t))
    print("PASS · English and Chinese manuscripts, source links and perturbations")
