"""Offline checks for data labels, node IDs and arrow multiplicity in the rendered SVG."""
import copy
import json
import sys
import tempfile
from pathlib import Path
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from style_and_asset_extractor import discover_and_extract, validate_and_patch_plan
from svg_series_unifier import execute_series_build
from series_consistency_auditor import audit_series


def trial(root, **options):
    src, work, out = root / "input", root / "work", root / "out"
    src.mkdir(parents=True)
    graph = {"figure_id": "panel", "action": "synthesize_new", "preview_dpi": 100,
             "nodes": [{"id": 0, "label": 0}, {"id": 1, "label": "1 mM"}], **options}
    case = src / "case.json"
    case.write_text(json.dumps({"case_id":"graph", "figures":[graph]}), encoding="utf8")
    discover_and_extract(case, work, out, publish_configs_to_output=False)
    plan = work / "series_plan.json"
    fig = json.loads(plan.read_text(encoding="utf8"))["figures"][0]
    assert [(n["id"], n["label"]) for n in fig["nodes"]] == [("0","0"), ("1","1 mM")]
    verdict = validate_and_patch_plan(plan, output_dir=out)
    return fig, verdict, plan, work, out


def run(root):
    for name, opts, code in [
        ("missing", {}, "missing_explicit_edges_or_auto_chain"),
        ("invalid", {"edges":[{"from":0}]}, "unresolved_edge_endpoint"),
    ]:
        fig, result, *_ = trial(root/name, **opts)
        assert not result["valid"] and any(e["code"]==code for e in result["errors"])
        if name == "missing":
            assert not fig["edges"]

    for name, opts, expected in [
        ("independent", {"edges":[]}, 0),
        ("disabled", {"auto_chain":False}, 0),
        ("chain", {"auto_chain":True}, 1),
        ("reverse", {"edges":[{"source":1, "target":0, "label":0}]}, 1),
        ("two_way", {"edges":[{"from":0,"to":1,"bidirectional":True}]}, 1),
        ("forward", {"edges":[{"from":0,"to":1,"label":"10 min"}]}, 1),
    ]:
        fig, result, plan, work, out = trial(root/name, **opts)
        assert result["valid"], result
        build = execute_series_build(plan, out, work)
        svg = Path(build["figures"][0]["output_svg"])
        def audit():
            return audit_series(plan, work/"build_summary.json", out)
        report = audit()
        assert report["passed"], (name, report["dimensions"])
        tree = ET.parse(svg)
        paths = [e for e in tree.iter() if e.get("class") == "sci-connector"]
        assert len(paths)==expected
        if name=="reverse":
            assert (paths[0].get("data-from"),paths[0].get("data-to")) == ("1","0")
            assert fig["edges"][0]["label"] == "0"
        if name!="forward":
            continue
        assert "10 min" in "".join(tree.getroot().itertext())
        parents = {e:p for p in tree.iter() for e in p}
        clone = copy.deepcopy(paths[0])
        clone.set("id","additional-line")
        parent = parents[paths[0]]
        parent.append(clone)
        tree.write(svg,encoding="utf8")
        extra = audit()["dimensions"]["content_preservation"]["edge_direction_mismatches"]
        assert any(e["issue"]=="extra" and e["actual_count"]==2 for e in extra), extra
        parent.remove(clone)
        head = next(e for e in tree.iter() if e.get("class")=="sci-arrowhead")
        parents[head].remove(head)
        tree.write(svg,encoding="utf8")
        lost = audit()["dimensions"]["content_preservation"]["edge_direction_mismatches"]
        assert any(e["issue"]=="missing" and e["actual_count"]==0 for e in lost), lost
    print("PASS zero IDs and labels, invalid endpoints, empty/implicit/explicit graphs, both directions, duplicate connectors and missing arrowheads")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder))
