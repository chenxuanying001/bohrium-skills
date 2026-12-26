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
    rows=["Delay 0.50 ms outdoors.","Delay 0.5 ms outdoors.","Delay 12 ms underground.",
          "Delay 8 ms indoors.","Delay 9 ms indoors."]
    save(folder/"study.json",{"source_id":"StudyX","paragraphs":[{"paragraph_id":"para"+str(i),"text":t}
           for i,t in enumerate(rows)]})
    work,src=index(root,tmp)
    cards=[{"id":"n"+str(i),"field":"result","text":t,"conditions":t.split()[-1][:-1],
            "metric":"delay","value":"2" if i==2 else t.split()[1],"unit":"ms",
            "refs":[next(r["id"] for r in src if r["text"]==t)]} for i,t in enumerate(rows)]
    out,flags=build(root,"notes.py",work,{"papers":["study.json"],"fields":["result"],"cards":cards},"generated")
    stored={x["id"]:x for x in load(out/"cards.json")["cards"]}
    import subprocess
    answer=subprocess.check_output([sys.executable,"-B",str(root/"scripts/notes.py"),"query",
                                    str(out/"cards.json"),"para1"],encoding="utf8")
    return {"decimal_equivalence":all(stored[i].get("status")!="conflict" for i in ("n0","n1")),
            "false_substring_blocked":"n2" not in stored and "value_not_in_note" in flags,
            "both_alternatives_linked":all(stored[x].get("conflicting_cards")==[y] for x,y in (("n3","n4"),("n4","n3"))),
            "paragraph_search":[json.loads(s)["id"] for s in answer.splitlines()]==["n1"]}

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as t:
        report=exercise(ROOT,Path(t))
        print(json.dumps(report,ensure_ascii=False))
        assert all(report.values()), report
