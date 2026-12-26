"""Reopen exported files, compare scalar measurements, then damage copies to test rejection."""
import json
from pathlib import Path
import re
import sys
import tempfile
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import journal_report as jr
from scripts import preflight_inspector as pi
from scripts.export_core import run_export_pipeline
from scripts.spec_parser import parse_spec_dict


def check(folder):
    req = json.loads((ROOT / "examples/journal.json").read_text(encoding="utf8"))
    job = folder / "requirements.json"
    for fmt in ("PDF", "EPS", "TIFF"):
        req.update(format=fmt, file_name="probe." + fmt.lower())
        if fmt == "TIFF":
            req.update(dpi=600, compression="LZW", color_mode="CMYK",
                       fonts=None, min_line_width_pt=None)
        spec = parse_spec_dict(req)
        job.write_text(json.dumps(req), encoding="utf8")
        run_export_pipeline(job, ROOT / "examples/pulse.py", folder)
        path = folder / req["file_name"]
        report = json.loads((folder / "preflight.json").read_text(encoding="utf8"))
        def verify(record, expected):
            assert set(record) == {"file", "checks", "all_pass"}
            assert record["file"] == path.name
            checks = record["checks"]
            assert all(set(c) == {"required","measured","pass"} and isinstance(c["pass"],bool)
                       for c in checks.values())
            assert record["all_pass"] == all(c["pass"] for c in checks.values()) == expected, checks
            assert abs(checks["file_size_mb"]["measured"] - path.stat().st_size / 1048576) < 1e-8
            return checks
        def reread():
            raw = pi.run_preflight_inspection(path, spec, {}, {})
            return jr.journal_readback(path, spec, raw)
        checks = verify(report, True)
        if fmt == "PDF":
            from pypdf import PdfReader
            pages = PdfReader(str(path)).pages
            assert len(pages) == 1 and "Pulse A" in pages[0].extract_text()
            width = float(pages[0].mediabox.width)*25.4/72
            with patch.object(pi,"get_pymupdf_module",return_value=(None,None)), \
                    patch.object(jr,"get_pymupdf_module",return_value=(None,None)):
                fallback = verify(reread(),True)
            for key in ("width_mm","height_mm","min_line_width_pt"):
                assert abs(checks[key]["measured"] - fallback[key]["measured"]) < .001
        elif fmt == "TIFF":
            with Image.open(path) as im:
                width = im.width * 25.4 / float(im.tag_v2[282])
                assert im.n_frames == 1 and checks["color_mode"]["measured"] == im.mode == "CMYK"
                assert im.tag_v2[259] == 5 and checks["compression"]["measured"] == "LZW"
                assert float(im.tag_v2[282]) == float(im.tag_v2[283]) == checks["dpi"]["measured"] == 600
                im.load()
                copy = im.copy()
            copy.save(path, compression="raw", dpi=(300,300))
            wrong = verify(reread(),False)
            assert not any(wrong[k]["pass"] for k in ("width_mm","dpi","compression"))
        else:
            original = path.read_bytes()
            box = re.search(rb"(?m)^%%HiResBoundingBox:\s*(.*)",original)[1]
            x,_,right,_ = map(float,box.split())
            width = (right-x)*25.4/72
            for pattern, replacement, key in (
                (rb"(?m)^%%BoundingBox:.*",b"%%BoundingBox: 0 0 1 1","bounding_box_enclosure"),
                (rb"/[^\s/]+\s+glyphshow\b",b"/missingGlyphProbe glyphshow","fonts"),
                (rb"(?m)^[0-9.]+ setlinewidth\b", b"0.125 setlinewidth","min_line_width_pt"),
            ):
                damaged,count = re.subn(pattern,replacement,original,count=1)
                assert count==1 and damaged != original
                path.write_bytes(damaged)
                assert not verify(reread(),False)[key]["pass"]
            path.write_bytes(original)
        assert abs(checks["width_mm"]["measured"]-width)<.001
        print(fmt, "independent readback and consistency checks passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(tmp))
