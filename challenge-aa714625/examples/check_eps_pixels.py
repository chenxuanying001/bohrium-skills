"""Read actual EPS image bytes, affine image dimensions and publication DPI."""
import json
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.export_core import run_export_pipeline
from matplotlib.backends.backend_ps import RendererPS

PLOT = """
import matplotlib.pyplot as plt
import numpy as np

def make_figure():
    fig, ax = plt.subplots(figsize=(3, 3))
    a = np.zeros((NPIX, NPIX, 4), dtype=np.uint8)
    a[:, :, 0] = 255
    a[:, :, 3] = OPACITY
    ax.imshow(IMAGE, interpolation=INTERP, alpha=ALPHA)
    ax.set_title("Signal")
    return fig
"""


def check(root, tag, pixels, opacity, rgb, interpolation, alpha, green):
    d = root / tag
    d.mkdir()
    source = d / "plot.py"
    text = (PLOT.replace("NPIX", str(pixels)).replace("OPACITY", str(opacity))
            .replace("IMAGE", "a[:, :, :3]" if rgb else "a")
            .replace("INTERP", repr(interpolation)).replace("ALPHA", alpha))
    source.write_text(text, encoding="utf8")
    spec = dict(journal="Example", file_name="signal.eps", format="EPS", width_mm=50.8,
                max_height_mm=70, dpi=300, color_mode="RGB", compression=None,
                transparency_allowed=False, fonts="embed", min_line_width_pt=.55, max_file_size_mb=5)
    req = d / "requirements.json"
    req.write_text(json.dumps(spec), encoding="utf8")
    original = RendererPS.draw_image
    run_export_pipeline(req, source, d)
    assert RendererPS.draw_image is original
    checks = json.loads((d / "preflight.json").read_text(encoding="utf8"))["checks"]
    body = (d / "signal.eps").read_text(encoding="latin1").split("%%EndProlog")[-1]
    assert body.count("colorimage") == 1 and "glyphshow" in body
    payload = body.split("colorimage", 1)[1].split("grestore", 1)[0]
    raw = bytes.fromhex(payload)
    w, h = map(int, re.search(r"(?m)^(\d+)\s+(\d+)\s+8\s*\[", body).groups())
    assert len(raw) == 3 * w * h
    center = (w*(h//2) + w//2)*3
    r,g,b = raw[center:center+3]
    assert r == 255 and max(abs(g-green), abs(b-green)) <= 1, (tag, r,g,b)
    dpi = checks["dpi"]["measured"]
    assert dpi and checks["dpi"]["pass"] == (dpi >= 300)
    if interpolation == "none":
        assert (w, h) == (pixels, pixels)
        assert (200 < dpi < 900) if pixels >= 480 else (0 < dpi < 120)
    else:
        assert abs(dpi - 301) < .1
    if pixels < 120:
        assert not checks["embedded_bitmap_native_dpi"]["pass"]
    print(tag, (r,g,b), "embedded DPI", dpi, "native size", pixels)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch)
        check(root, "scalar", 600, 255, True, "nearest", "0.25", 191)
        check(root, "rgba", 600, 128, False, "nearest", "None", 127)
        check(root, "native", 480, 128, False, "none", "0.5", 191)
        check(root, "plane", 80, 255, True, "none", "np.full(a.shape[:2], .25)", 191)
        check(root, "undersampled", 80, 255, True, "nearest", "1.0", 0)
