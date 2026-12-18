"""Offline native-candidate fixture. No network or image model is used by this test."""
import base64, io, json, sys, tempfile
from pathlib import Path
from xml.etree import ElementTree as ET
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from style_and_asset_extractor import discover_and_extract, validate_and_patch_plan
from svg_series_unifier import execute_series_build, unify_raster_panel_svg
from series_consistency_auditor import audit_series
from svg_geometry_and_css import slugify_id


def run(d):
    inp, work, out = d/'input', d/'work', d/'output'
    inp.mkdir()
    ids = ["阶段甲","阶段乙","CO","Co"]
    assert len(set(map(slugify_id,ids))) == 4
    case = {"case_id":"reuse", "require_image_gen":True,
            "assets":[{"asset_id":"探针","meaning":"probe"}],
            "regenerate_role_masters":["探针"],"preview_dpi":120,
            "figures":[{"figure_id":name, "action":"synthesize_new", "edges":[],
                        "nodes":[{"id":"p","asset_id":"探针","label":"Probe", "count":n}],
                        "required_assets":[{"node_id":"p","asset_id":"探针","required_count":n}]}
                       for n,name in enumerate(ids[:2],1)]}
    path = inp/'case.json'
    path.write_text(json.dumps(case),encoding='utf8')
    discover_and_extract(path, work, out, publish_configs_to_output=False)
    plan = work/'series_plan.json'
    assert validate_and_patch_plan(plan,output_dir=out)['valid']
    orig = (work/'asset_catalog_full.json').read_bytes()
    fixture = Image.new('RGBA',(96,96))
    ImageDraw.Draw(fixture).ellipse((9,9,87,87),fill='#087689')
    fixture.save(work/'fixture.png')
    native = work/'native_image_candidates.json'
    native.write_text(json.dumps({"candidates":[{"role_id":"探针","image_path":str(work/'fixture.png'),
                                                  "tool":"offline_fixture"}]}),encoding='utf8')
    build = execute_series_build(plan,out,work)
    def audit():
        return audit_series(plan,work/'build_summary.json',out)
    report = audit()
    assert report['passed'], report['dimensions']
    assert [f['placed_asset_counts']['探针'] for f in build['figures']] == [1,2]
    assert all(f['image_gen_consumed'] for f in build['figures'])
    assert orig == (work/'asset_catalog_full.json').read_bytes()
    svg = Path(build['figures'][1]['output_svg'])
    svg.write_bytes(svg.read_bytes().replace(b'data:image/png;base64,',b'data:image/png;base64,X'))
    assert not audit()['passed']
    native.write_text('{"candidates":[]}', encoding='utf8')
    retry = execute_series_build(plan,out,work)
    assert not any(f['image_gen_consumed'] for f in retry['figures'])
    assert not audit()['passed']
    src = work/'graph.png'
    fixture.save(src)
    panel = {"figure_id":"spectrum", "protected_regions":[dict(x=8,y=8,width=40,height=40)],
             "text_free_zones":[dict(x=10,y=10,w=70,h=70,clear_mask_before_overlay=True)],
             "overlay_labels":[dict(x=30,y=28,text="350 K")],"preserve_labels":["350 K","350 K"]}
    xml, meta = unify_raster_panel_svg(src,panel,json.loads(plan.read_text(encoding='utf8'))['style_config'],{})
    uri = next(e.get('href') for e in ET.fromstring(xml).iter() if e.tag.endswith('image'))
    actual = Image.open(io.BytesIO(base64.b64decode(uri.split(',')[1]))).convert("RGBA")
    assert actual.crop((8,8,48,48)).tobytes() == fixture.crop((8,8,48,48)).tobytes()
    assert meta["unified_labels"].count("350 K") == 2
    print("PASS multilingual IDs, shared master 1+2, altered SVG, empty retry, locked RGBA, duplicate labels")

if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp))
