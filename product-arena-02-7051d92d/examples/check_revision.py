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


def check_markup(tmp,tools):
    sample="# Results\n\n| Method | Time |\n| --- | --- |\n| A | 8 ms |\n\nSee [the protocol](guide.md).\n"
    tex="\\begin{table}\n\\label{tab:results}\n\\end{table}\n"
    d=tmp/"sources"
    d.mkdir()
    (d/"article.md").write_text(sample,encoding="utf-8")
    (d/"table.tex").write_text(tex,encoding="utf-8")
    work,out=tmp/"work",tmp/"out"
    commands([tools/"folio.py","index",d,work])
    plan=tmp/"markup-plan.json"
    commands([tools/"polish.py","seed",work,plan,"--no-sentences"])
    instructions=load(plan)
    instructions["terms"]={"Method":"Method"}
    for row in instructions["rows"]:
        row.update(after=row["before"],kind="unchanged",reason="Keep structure.")
    dump(plan,instructions)
    commands([tools/"polish.py",work,plan,out])
    text=(out/"manuscript.md").read_text(encoding="utf-8")
    assert text==sample+"\n"+tex
    for row in instructions["rows"]:
        row["after"]=row["after"].replace("guide.md","other.md").replace("tab:results","tab:unknown")
    dump(plan,instructions)
    commands([tools/"polish.py",work,plan,out])
    assert sum(f["code"]=="review_document_structure" for f in load(out/"audit.json")["flags"])==2

def selftest():
    root=Path(__file__).resolve().parents[1]
    tools=root/"scripts"
    tool=tools/"polish.py"
    with tempfile.TemporaryDirectory(prefix="editing ") as folder:
        home=Path(folder)
        rows=compare(root,home,False)
        check_markup(home,tools)
        assert all(r["passed"] for r in rows),[r for r in rows if not r["passed"]]
        original="The sensor show a lag of 8 ms [2]. It may depend on humidity.\nThe sensor were not tested at 5 °C."
        src=home/"draft.txt"
        src.write_text(original,encoding="utf-8")
        w,out=home/"working",home/"out"
        commands([tools/"folio.py","index",src,w])
        plan=home/"master.json"
        commands([tool,"seed",w,plan])
        data=load(plan)
        assert len(data["rows"])==3
        data["terms"]={"sensor":"sensor"}
        edits=[("The sensor shows a lag of 8 ms [2].","agreement","Use singular agreement."),
               ("The lag depends on humidity.","clarity","Replace a pronoun. Intentionally drops hedging."),
               ("The sensor was not tested at 5 °C.","agreement","Align the passive auxiliary with sensor.")]
        for r,(new,kind,why) in zip(data["rows"],edits):
            r.update(after=new,kind=kind,reason=why)
        dump(plan,data)
        commands([tool,w,plan,out])
        review=load(out/"choices.json")
        assert len(review["rows"])==3
        assert any(f["item"]=="S00001.2" and f["code"]=="review_hedge" for f in load(out/"audit.json")["flags"])
        dest=home/"reviewed.json"
        notes=home/"decision.json"
        second=review["rows"][1]
        second["decision"]="revert"
        dump(notes,review)
        commands([tool,"decide",w,plan,notes,dest],ok=(2,))
        assert not dest.exists()
        second["note"]="Keep may pending author confirmation."
        dump(notes,{**review,"plan_id":"outdated"})
        commands([tool,"decide",w,plan,notes,dest],ok=(2,))
        assert not dest.exists()
        dump(notes,{**review,"rows":review["rows"][:2]})
        commands([tool,"decide",w,plan,notes,dest],ok=(2,))
        assert not dest.exists()
        dump(notes,review)
        commands([tool,"decide",w,plan,notes,dest])
        assert load(plan)==data
        final=home/"accepted"
        commands([tool,w,dest,final])
        manuscript=(final/"manuscript.md").read_text(encoding="utf-8")
        assert manuscript=="The sensor shows a lag of 8 ms [2]. It may depend on humidity.\n\nThe sensor was not tested at 5 °C.\n"
        delivered=load(final/"alignment.json")
        assert delivered[1]["kind"]=="reverted" and delivered[1]["reverted"]["after"]==edits[1][0]
        assert not delivered[1]["diff"]
        assert not any(x["code"]=="review_hedge" for x in load(final/"audit.json")["flags"])
        source_text=original.splitlines()
        for entry in delivered:
            pin=entry["source"]
            assert source_text[pin["loc"]["line"]-1][pin["start"]:pin["end"]]==entry["before"]
            restored=entry["after"]
            for step in reversed(entry["diff"]):
                p,q=step["after"]
                assert restored[p:q]==step["inserted"]
                restored=restored[:p]+step["removed"]+restored[q:]
            assert restored==entry["before"]
        with (final/"changes.csv").open(encoding="utf-8-sig",newline="") as handle:
            assert [r["category"] for r in csv.DictReader(handle)]==["agreement","reverted","agreement"]
        print(json.dumps({"fault_checks":sum(r["expected"] is not None for r in rows),
              "controls":sum(r["expected"] is None for r in rows),"all_passed":True,
              "kept":2,"reverted":1,"diff_replays":3,"refused_edits":3,"markup_roundtrip":True,"markup_changes_found":2}))
if __name__=="__main__":
    selftest()
