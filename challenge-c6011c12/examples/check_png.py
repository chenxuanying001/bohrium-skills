"""Reopen real PNG artwork and verify the registered icon, data patch and density."""
import json,sys,tempfile
from pathlib import Path as P
sys.path.insert(0,str(P(__file__).resolve().parents[1]/"scripts"))
from style_and_asset_extractor import discover_and_extract,validate_and_patch_plan
from svg_series_unifier import execute_series_build
from series_consistency_auditor import audit_series
from PIL import Image,ImageDraw
with tempfile.TemporaryDirectory() as tmp:
    d=P(tmp)
    src=d/"in"; src.mkdir()
    work=d/"work"; out=d/"out"
    bg=Image.new("RGB",(360,160),"white")
    ImageDraw.Draw(bg).line((12,14,60,54,77,16),fill="#334477",width=3)
    bg.save(src/"panel.png")
    case={"case_id":"panels","figures":[{"figure_id":"A","render_mode":"pure_png","source_raster":"panel.png","preview_dpi":144,
           "protected_regions":[{"x":0,"y":0,"width":80,"height":64}],
           "required_assets":[{"asset_id":"module","required_count":1,"node_id":"B"}],
           "placement_slots":[{"slot_id":"m","asset_id":"module","node_id":"B","x":120,"y":48,"width":64,"height":64}]}]}
    f=src/"case.json";f.write_text(json.dumps(case),encoding="utf8")
    discover_and_extract(f,work,out,publish_configs_to_output=False)
    plan=work/"series_plan.json"
    assert validate_and_patch_plan(plan,output_dir=out)["valid"]
    def build():
        return execute_series_build(plan,out,work)["figures"][0]
    def audit():
        return audit_series(plan,work/"build_summary.json",out)
    r=build()
    assert r["placed_asset_counts"]=={"module":1}
    with Image.open(r["output_png"]) as actual:
        assert abs(actual.info["dpi"][0]-144)<.1
        assert len(actual.crop((120,48,184,112)).getcolors(10000))>1
        assert actual.convert("RGB").crop((0,0,80,64)).tobytes()==bg.crop((0,0,80,64)).tobytes()
    assert audit()["passed"],audit()["dimensions"]
    bg.save(r["output_png"],dpi=(144,144))
    assert not audit()["passed"]
    cfg=json.loads(plan.read_text(encoding="utf8"))
    cfg["figures"][0]["placement_slots"][0]["x"]=12
    plan.write_text(json.dumps(cfg),encoding="utf8")
    try:
        build()
    except ValueError as e:
        assert "overlap" in str(e)
    else:
        raise AssertionError("Protected area was overwritten")
    assert Image.open(src/"panel.png").tobytes()==bg.tobytes()
    print("PASS exact icon, 144 DPI, unchanged data, erased icon rejection and overlap rejection")
