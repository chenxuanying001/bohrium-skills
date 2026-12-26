"""Rebuild synthetic inputs and inspect the generated deliverables offline."""
import csv, json, sys, tempfile
from pathlib import Path
from copy import deepcopy
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"examples"))
from check_revision import build, index, load, save


def exercise(root,tmp):
    folder=tmp/"inputs"
    folder.mkdir()
    lines=["Clock report | Test Team | 2024 | v2",
           "In winter, Sensor A was 4 ms higher than Sensor B.",
           "In summer, Sensor A was 7 ms higher than Sensor B.",
           "In spring, Sensor A was 9 ms lower than Sensor B.",
           "In autumn, Sensor A was not higher than Sensor B."]
    (folder/"report.txt").write_text("\n".join(lines),encoding="utf8")
    work,rows=index(root,tmp)
    def claim(i,label,refs):
        return {"paper":"doc","id":label,"subject":"Sensor A","object":"Sensor B","predicate":"higher_than",
           "condition":lines[i].split()[1].rstrip(","),"text":lines[i],"support":"direct",
           "modality":"observed","polarity":"positive","confidence":"high","basis":"Check the stated difference.",
           "refs":[rows[j]["id"] for j in refs]}
    claims=[dict(claim(1,"winter",[1,2]),value=4,unit="ms"),
            dict(claim(1,"borrowed",[2,1]),value=7,unit="ms",text=lines[1].replace("4 ms","7 ms")),
            dict(claim(3,"spring",[1,3]),predicate="lower_than",value=9,unit="ms"),
            dict(claim(4,"negated",[4]),text=lines[4].replace("not ",""))]
    plan={"papers":{"doc":{"file":"report.txt","title":"Clock report","year":2024,"authors":["Test Team"],
                      "version":"v2","refs":[rows[0]["id"]]}},"claims":claims}
    out,flags=build(root,"nanopub.py",work,plan,"generated")
    stored={x["id"]:x for x in load(out/"claims.json")["claims"]}
    return {"minimal_winter":[x["quote"] for x in stored["winter"]["anchors"]]==[lines[1]],
            "other_value_rejected":"borrowed" not in stored and "wrong_condition_value" in flags,
            "spring_kept":"spring" in stored and stored["spring"]["refs"][0]["quote"]==lines[3],
            "negation_not_positive":"negated" not in stored and "negated_comparison" in flags}

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as t:
        report=exercise(ROOT,Path(t))
        print(json.dumps(report,ensure_ascii=False))
        assert all(report.values()), report
