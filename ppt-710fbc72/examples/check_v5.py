"""Reproducible local regression on invented inputs. No remote services."""
import sys, json, tempfile, copy, csv, math, subprocess, sqlite3
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
S=ROOT/"scripts"
sys.path.insert(0,str(S))
def get(p):
    return json.loads(p.read_text(encoding="utf8"))
def put(p,v):
    p.write_text(json.dumps(v,ensure_ascii=False),encoding="utf8")
def call(sc,*args,ok=True):
    p=subprocess.run([sys.executable,"-B",S/sc,*args],capture_output=True,encoding="utf8",errors="replace")
    if (p.returncode==0)!=ok:
        raise AssertionError((p.returncode,p.stdout[-500:],p.stderr[-480:]))
    return p

from pptx import Presentation
from pptx.util import Inches
from pptx.enum.shapes import MSO_SHAPE,MSO_CONNECTOR,MSO_SHAPE_TYPE
def test(tmp):
    ip=tmp/"input";ip.mkdir()
    out,w=tmp/"out",tmp/"work"
    target=Presentation();target.save(ip/"template.pptx")
    prs=Presentation()
    for i in range(3):
        s=prs.slides.add_slide(prs.slide_layouts[1]);s.shapes.title.text=["Assay structure","Sample flow","Interpretation"][i]
        s.placeholders[1].text="The two conditions use the same assay."
        s.notes_slide.notes_text_frame.text="The starting deck describes a fixed reference and a separate readout."
        if i==1:
            nodes=[s.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(x), Inches(3), Inches(3), Inches(1.4)) for x in (1,6)]
            nodes[0].text="Reference";nodes[1].text="Readout"
            link=s.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(4),Inches(3.7), Inches(6), Inches(3.7))
            link.begin_connect(nodes[0],3);link.end_connect(nodes[1],1)
    prs.save(ip/"starting_deck.pptx")
    put(ip/"case.json",{"case_id":"local-diagram","starting_deck":"starting_deck.pptx","template_pptx":"template.pptx",
        "constraints":{"slide_count":3,"language":"en","duration_minutes":3},"output_contract":{"required":["case_id","status"]}})
    args=["--case",ip/"case.json","--work-dir",w,"--out-dir",out]
    call("ppt_toolkit.py","inspect",*args)
    call("ppt_toolkit.py","build",*args)
    result=Presentation(next(out.glob("*.pptx")))
    groups=[s for p in result.slides for s in p.shapes if s.shape_type==MSO_SHAPE_TYPE.GROUP]
    assert len(groups)==1 and len(groups[0].shapes)==3
    found={s.text:s.shape_id for s in groups[0].shapes if s.has_text_frame}
    assert set(found)=={"Reference","Readout"}
    ids=[int(z.get("id")) for z in groups[0]._element.iter() if z.tag.split("}")[-1] in ("stCxn","endCxn")]
    assert ids==[found["Reference"],found["Readout"]]
    print("Saved, reopened: two editable nodes with a connector bound to the correct endpoints.")

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        test(Path(tmp))
    print("PASS")
