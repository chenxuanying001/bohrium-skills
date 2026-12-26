"""Exercise the standalone TIFF CLI with real 600, 900 and 1200 dpi renders."""
from pathlib import Path
import hashlib
import json
import os
import subprocess
import sys
import tempfile

from PIL import Image


DRAW = """
import numpy as np
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

def make_figure():
    f = plt.figure(figsize=(7, 4))
    ax = f.add_axes((.12, .18, .8, .65))
    x = np.linspace(0, 6, 300)
    ax.plot(x, np.sin(x), lw=1.1, label="Sample A")
    ax.fill_between(x, np.sin(x)-.3, np.sin(x)+.3, color="#ff0000", alpha=.2)
    ax.annotate("Peak", xy=(1.57, .92), xytext=(2.9, .8), arrowprops={"arrowstyle": "->"})
    ax.legend(loc="lower left")
    ax.set(title="Experiment A   |   calibrated sweep", xlabel="Time (s)", ylabel="Signal")
    f.add_artist(Rectangle((.02, .90), .045, .07, fc="red", ec="none",
                           alpha=.25, transform=f.transFigure))
    return f
"""


def check(tmp, package):
    src = tmp / "曲线 1.py"
    src.write_text(DRAW, encoding="utf-8")
    env = dict(os.environ, MPLBACKEND="Agg", MPLCONFIGDIR=str(tmp / "matplotlib"))
    stats = {}
    for key, mode, dpi, width, cap, compression, limit in (
        ("rgb", "RGB", 600, 175, 116, "LZW", 8),
        ("ink", "CMYK", 900, 155, 85, "LZW", 8),
        ("gray", "Grayscale", 1200, 152, 88, "LZW", 8),
        ("compact", "RGB", 600, 175, 116, "LZW", .30),
        ("compactC", "CMYK", 900, 155, 85, "LZW", .65),
        ("impossible", "RGB", 600, 175, 116, "LZW", .001),
        ("optional", "RGB", 600, 175, 116, None, .001),
    ):
        out = tmp / key
        req = dict(journal="Example", file_name="实验 1.tif", format="TIFF",
                   width_mm=width, max_height_mm=cap, dpi=dpi, color_mode=mode,
                   compression=compression, transparency_allowed=False, fonts=None,
                   min_line_width_pt=None, max_file_size_mb=limit)
        cfg = tmp / (key + ".json")
        cfg.write_text(json.dumps(req, ensure_ascii=False), encoding="utf-8")
        p = subprocess.run([sys.executable, "-B", "-X", "utf8",
                            package / "export_artwork.py", cfg, src, out],
                           cwd=tmp, env=env, capture_output=True, timeout=120)
        path = out / req["file_name"]
        assert path.is_file(), (key, p.returncode, p.stderr[-500:])
        report = json.loads((out / "preflight.json").read_bytes())
        assert (out / "result.json").is_file() and report["file"] == path.name
        checks = report["checks"]
        failed = {k for k, c in checks.items() if not c["pass"]}
        assert report["all_pass"] is (not failed)
        size = path.stat().st_size
        assert abs(checks["file_size_mb"]["measured"] - size / (1024**2)) <= 1e-6
        assert checks["file_size_mb"]["pass"] is (size <= limit * (1024**2))
        assert failed == ({"file_size_mb"} if limit < 0.01 else set()), (key, report)
        digest = hashlib.sha256()
        with Image.open(path) as image:
            image.load()
            assert image.format == "TIFF" and image.n_frames == 1
            assert image.mode == ("L" if mode == "Grayscale" else mode)
            assert "A" not in image.getbands() and "transparency" not in image.info
            assert image.tag_v2[296] == 2
            assert float(image.tag_v2[282]) == float(image.tag_v2[283]) == dpi
            if compression:
                assert image.tag_v2[259] == 5 and checks["compression"]["measured"] == "LZW"
            else:
                assert image.tag_v2[259] in (5, 8, 32946)
            assert checks["color_mode"]["measured"] == mode
            assert checks["transparency"]["measured"] == "none"
            assert checks["dpi"]["measured"] == dpi
            assert image.width == round(width * dpi / 25.4)
            assert image.height == min(round(width * dpi / 25.4 * 4 / 7), int(cap * dpi / 25.4))
            assert abs(checks["width_mm"]["measured"] - image.width * 25.4 / dpi) < 1e-5
            assert abs(checks["height_mm"]["measured"] - image.height * 25.4 / dpi) < 1e-5
            if mode == "RGB":
                swatch = image.getpixel((round(image.width * .04), round(image.height * .065)))
                assert all(abs(x-y) <= 2 for x, y in zip(swatch, (255, 191, 191)))
            for row in range(0, image.height, 128):
                band = image.crop((0, row, image.width, min(row + 128, image.height)))
                digest.update(band.tobytes())
            stats[key] = dict(pixels=image.size, bytes=size, sha256=digest.hexdigest(),
                              passed=report["all_pass"])
        if key in ("compact", "impossible", "optional"):
            assert stats[key]["sha256"] == stats["rgb"]["sha256"]
    assert stats["ink"]["sha256"] == stats["compactC"]["sha256"]
    print(json.dumps(stats))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(tmp), Path(__file__).resolve().parents[1])
