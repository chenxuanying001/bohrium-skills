"""Independent bilingual alignment tests on invented examples."""
import json, sys, tempfile, subprocess, csv
from pathlib import Path

def sample(trans):
    # One test compares a row to its own indexed source, with the same glossary.
    T = {"method A":"方法 A","method B":"方法 B"} if trans else {"method A":"method A","method B":"method B"}
    U = lambda en,cn:cn if trans else en
    pairs = [
        ("units_good","The concentration was 2 mg/mL [3].",U("The concentration was 2 mg/mL [3].","浓度为 2 mg/mL [3]。"),{},None),
        ("units_denominator","The concentration was 2 mg/mL [3].",U("A concentration of 2 mg/L was measured [3].","浓度为 2 mg/L [3]。"),{},"changed_units"),
        ("anchor_number","Method A required 12 ms, whereas method B required 18 ms.",U("Method A took 18 ms, whereas method B took 12 ms.","方法 A 需要 18 ms，而方法 B 需要 12 ms。"),T,"review_claim_assignment"),
        ("anchor_negative","Method A did not change the error, but method B increased it.",U("Method A increased the error, but method B did not change it.","方法 A 增加了误差，但方法 B 未改变误差。"),T,"review_claim_assignment"),
        ("anchor_good","Method A required 12 ms, whereas method B required 18 ms.",U("Method B took 18 ms, whereas method A took 12 ms.","方法 B 需要 18 ms，而方法 A 需要 12 ms。"),T,None),
        ("paired_threshold","For x < 0.2 and y > 0.8, the method converged.",U("The method converged for x > 0.2 and y < 0.8.","当 x > 0.2 且 y < 0.8 时，该方法收敛。"),{},"changed_comparisons"),
        ("space_percent","The estimator reached 52% accuracy.",U("The estimator attained 52 % accuracy.","该估计器的准确率达 52 %。"),{},None),
        ("compound_micro","The sensor returned 7 µm.",U("A value of 7 μm was returned by the sensor.","传感器返回 7 μm。"),{},None),
        ("author_year","The estimator was calibrated (Li et al., 2023).",U("The estimator was calibrated (Li et al., 2023).","估计器已校准（Li et al.，2023）。"),{},None),
        ("cite_optional",r"The calibration followed \citep[p. 7]{Lin2023}.",U(r"We calibrated using \citep[p. 7]{Tan2023}.",r"校准参照 \citep[p. 7]{Tan2023}。"),{},"changed_citations"),
        ("full_math","The curve was $x_i=3$ [8].",U("The curve was $x_j=3$ [8].","曲线为 $x_j=3$ [8]。"),{},"changed_math"),
        ("glossary_duplicate","Bias and offset were recorded.",U("We recorded bias.","记录了偏差。"),{"bias":U("bias","偏差"),"offset":U("bias","偏差")},"term_drift"),
    ]
    if trans:
        pairs.extend([
            ("glossary_overlap","The calibration curve and calibration were revised.","校准曲线与校准流程得到修订。",{"calibration curve":"校准曲线","calibration":"校准"},None),
            ("glossary_shadow","The calibration curve and calibration were revised.","校准曲线与标定流程得到修订。",{"calibration curve":"校准曲线","calibration":"校准"},"term_drift"),
            ("header_figure","Fig. 4. Sampling error.", "图 4. 抽样误差。",{},None),
            ("header_moved","Fig. 4. Sampling error.", "表 4. 抽样误差。",{},"changed_figure"),
        ])
    else:
        pairs.extend([
            ("split_claim","The sensor may detect particles, but the probe does not.", "The sensor does not detect particles, but the probe may.",{"sensor":"sensor","probe":"probe"},"review_claim_assignment"),
            ("promotion","The samples probably follow a normal distribution.","The samples must follow a normal distribution.",{},"review_certainty"),
            ("strength","The samples probably follow a normal distribution.","The samples likely follow a normal distribution.",{},None),
            ("style","The results are definitely groundbreaking.","The results indicate a difference.",{},"review_certainty"),
        ])
    return pairs

def commands(args,ok=(0,)):
    proc=subprocess.run([sys.executable,"-B",*map(str,args)],text=True,capture_output=True,encoding="utf-8",errors="replace")
    if proc.returncode not in ok:raise AssertionError((proc.returncode,proc.stdout[-250:],proc.stderr[-350:]))
    return proc
def load(p):return json.loads(p.read_text(encoding='utf-8-sig'))
def dump(p,obj):p.write_text(json.dumps(obj,ensure_ascii=False,indent=2),encoding="utf-8")
def compare(directory,tmp,trans):
    script=directory/"scripts"
    samples=sample(trans)
    source=tmp/"article.txt"
    source.write_text("\n".join(c[1] for c in samples),encoding="utf-8")
    index=tmp/"index";out=tmp/"draft"
    commands([script/"folio.py","index",source,index])
    plan={"scope":[f"S{i:05}" for i in range(1,len(samples)+1)],"terms":{},"sentences":False,"rows":[]}
    for unit,(case,src,target,terms,want) in zip(plan["scope"],samples):
        plan["terms"].update(terms)
        plan["rows"].append({"id":unit,"before":src,"after":target,"kind":"clarity","reason":"Synthetic comparison","verbatim_reason":"unaltered control"})
    dump(tmp/"plan.json",plan)
    commands([script/("translate.py" if trans else "polish.py"),index,tmp/"plan.json",out],ok=(0,2))
    audit=load(out/"audit.json")
    ans=[]
    for unit,(case,src,target,terms,want) in zip(plan["scope"],samples):
        flags=[x for x in audit["flags"] if x["item"]==unit]
        codes=[x["code"] for x in flags]
        errors=[x["code"] for x in flags if x["level"]=="error"]
        passed=want in codes if want else not errors
        ans.append(dict(case=case,expected=want,passed=passed,flags=codes,errors=errors))
    return ans


def selftest():
    root=Path(__file__).resolve().parents[1]
    tools=root/"scripts"
    tool=tools/"translate.py"
    with tempfile.TemporaryDirectory(prefix="alignment ") as folder:
        home=Path(folder)
        rows=compare(root,home,True)
        assert all(r["passed"] for r in rows),[r for r in rows if not r["passed"]]
        src=home/"note.md"
        before=["# Sensor lag","The sensor lag fell to 8 ms at 25 °C [1]. It may still vary.",
                "Table 1. Sensor lag","| Device | Sensor lag |","| --- | --- |","| A | 8 ms |"]
        translated=["# 传感器时延","传感器时延在 25 °C 时降至 8 ms [1]。仍可能发生波动。",
                    "表 1. 传感器时延","| 设备 | 传感器时延 |","| --- | --- |","| A | 8 ms |"]
        src.write_text("\n".join(before),encoding="utf-8")
        w,out=home/"working",home/"out"
        commands([tools/"folio.py","index",src,w])
        plan=home/"master0.json"
        commands([tool,"seed",w,plan])
        data=load(plan)
        assert len(data["rows"])==len(before)
        data["terms"]={"sensor lag":"传感器时延"}
        dump(plan,data)
        for n in range(2):
            packet=home/f"segment{n}.json"
            commands([tool,"next",w,plan,packet,"--limit","3"])
            batch=load(packet)
            assert batch["pending"]==len(before)-3*n
            assert [x["before"] for x in batch["rows"]]==before[n*3:3*n+3]
            for j,r in enumerate(batch["rows"],3*n):
                r.update(after=translated[j],reason="Preserve measurements and the agreed term.")
                if r["before"]==r["after"]:
                    r.update(verbatim_reason="Keep the table delimiter and data row.")
            nxt=home/f"master{n+1}.json"
            if n==0:
                dump(packet,{**batch,"rows":batch["rows"]+[batch["rows"][0]]})
                commands([tool,"merge",w,plan,packet,nxt],ok=(2,))
                assert not nxt.exists()
                dump(packet,{**batch,"terms":{"sensor lag":"other"}})
                commands([tool,"merge",w,plan,packet,nxt],ok=(2,))
                assert not nxt.exists()
            dump(packet,batch)
            commands([tool,"merge",w,plan,packet,nxt])
            if n==0:
                commands([tool,"merge",w,nxt,packet,home/"stale.json"],ok=(2,))
                assert not (home/"stale.json").exists()
                partial=home/"partial"
                commands([tool,w,nxt,partial],ok=(2,))
                assert load(partial/"audit.json")["data"]["missing_ids"]==["S00004","S00005","S00006"]
            plan=nxt
        commands([tool,w,plan,out])
        assert (out/"translation.md").read_text(encoding="utf-8").splitlines()==translated
        audit=load(out/"audit.json")
        assert audit["data"]["filled"]==audit["data"]["required"]==6
        assert audit["data"]["term_counts"]["sensor lag"]==[4,4]
        aligned=load(out/"alignment.json")
        assert len(aligned)==6
        assert all(row["source"]["quote"]==before[j] for j,row in enumerate(aligned))
        assert len(aligned[1]["before_sentences"])==len(aligned[1]["after_sentences"])==2
        for row in aligned:
            for term in row["term_map"]:
                for lo,hi in term["candidate_target_spans"]:
                    assert row["after"][lo:hi]==term["preferred"]
        print(json.dumps({"fault_checks":sum(r["expected"] is not None for r in rows),
                "controls":sum(r["expected"] is None for r in rows),"all_passed":True,
                "resumed_rows":6,"verified_glossary_hits":4,"refused_edits":3}))
if __name__=="__main__":
    selftest()
