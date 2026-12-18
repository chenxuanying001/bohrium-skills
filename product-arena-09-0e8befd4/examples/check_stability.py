"""Offline stability checks on generated materials, with no private or formal case data."""
import sys, csv, json, shutil, tempfile
from pathlib import Path
from copy import deepcopy
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
from check_revision import save, load, command, index, build
ROOT=HERE.parent


def experiment(root,tmp):
    folder=tmp/"inputs"
    folder.mkdir()
    lead="Reference readings. "
    winter="In winter, Sensor A was 4 ms higher than Sensor B."
    summer="In summer, Sensor A was 7 ms higher than Sensor B."
    lower="In summer, Sensor A was 7 ms lower than Sensor B."
    (folder/"report.txt").write_text("Clock report | Test Team | 2024 | v2\n"+lead+winter+" "+summer+"\n"+
                                    lead+lower+" "+winter+"\n",encoding="utf8")
    work,rows=index(root,tmp)
    plan={"papers":{"doc":{"file":"report.txt","title":"Clock report","year":2024,
                          "authors":["Test Team"],"version":"v2","refs":[rows[0]["id"]]}},
          "claims":[]}
    for tag,value,text in (("winter",4,winter),("summer",7,summer)):
        plan["claims"].append({"id":tag,"paper":"doc","condition":tag,"condition_mention":tag,"value":value,
           "unit":"ms","text":text,"subject":"Sensor A","object":"Sensor B","predicate":"higher_than",
           "support":"direct","modality":"observed","polarity":"positive","confidence":"high",
           "basis":"Both sensor labels and the seasonal difference are explicit.",
           "refs":[{"id":rows[1]["id"],"quote":winter+" "+summer}]})
    def test(p,label):
        out,flags=build(root,"nanopub.py",work,p,label)
        return load(out/"claims.json")["claims"],flags
    correct,flags=test(plan,"valid")
    report={"valid":len(correct),"minimal":sum(r["text"]==r["anchors"][0]["quote"] for r in correct)}
    for r in correct:
        p=r["anchors"][0]
        assert rows[1]["text"][p["start"]:p["end"]]==p["quote"]
    changed=deepcopy(plan)
    changed["claims"][0].update(value=7,text=winter.replace("4 ms","7 ms"))
    bad,flags=test(changed,"wrong_season")
    report["wrong_season_emitted"]=sum(x["id"]=="winter" for x in bad)
    report["other_season_retained"]=sum(x["id"]=="summer" for x in bad)
    changed=deepcopy(plan)
    changed["claims"][0]["refs"]=[rows[2]["id"]]
    changed["claims"][1].update(predicate="lower_than",text=lower,refs=[rows[2]["id"]])
    opposed,flags=test(changed,"opposite_directions")
    report["correct_with_opposite_signs"]=len(opposed)
    stable=deepcopy(plan)
    for row in stable["claims"]:
        row["refs"]=[{"file":"report.txt","line":2,"quote":row["text"]}]
    stable["papers"]["doc"]["refs"]=[{"file":"report.txt","quote":rows[0]["text"]}]
    (folder/"00.txt").write_text(winter+"\n"+summer,encoding="utf8")
    work,rows=index(root,tmp)
    again,flags=test(stable,"reindexed")
    report["relocated"]=len(again)
    report["same_uids"]=bool(again) and sorted(x["uid"] for x in correct)==sorted(x["uid"] for x in again)
    return report


def check():
    with tempfile.TemporaryDirectory() as t:
        report=experiment(ROOT,Path(t))
        assert report["valid"]==report["minimal"]==2,report
        assert not report["wrong_season_emitted"] and report["other_season_retained"]==1
        assert report["correct_with_opposite_signs"]==report["relocated"]==2
        assert report["same_uids"]
        print(json.dumps(report,ensure_ascii=False))


if __name__=="__main__":
    check()
