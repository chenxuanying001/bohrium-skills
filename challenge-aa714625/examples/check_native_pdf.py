"""Check native-image compositing, geometry and live text in the actual PDF."""
from pathlib import Path
import sys, json, subprocess, tempfile
try:
    import pymupdf as pdf
except ImportError:
    import fitz as pdf

PLOT = """
import numpy as np
from matplotlib import pyplot as plt

def make_figure():
    fig, axes = plt.subplots(1,2,figsize=(8,4))
    red = np.zeros((780,780,4), dtype=np.uint8)
    red[...,0] = 255
    red[...,3] = 128
    for i,ax in enumerate(axes):
        alpha = (.25,.50)[i]
        if PLANE: alpha = np.full(red.shape[:2],alpha)
        ax.imshow(red[...,:3] if i == 0 else red, alpha=alpha, interpolation="none")
        ax.set(title="Field "+str(i+1), xticks=[], yticks=[])
        ax.plot([10,755],[30,30], color="green",lw=.1)
    return fig
"""

def run(path, mode, plane):
    case=path/(mode+str(int(plane)))
    case.mkdir()
    spec=dict(journal="Test",file_name="fields.pdf",format="PDF",width_mm=105,
              max_height_mm=70,dpi=300,color_mode="RGB",compression=None,
              transparency_allowed=False,fonts=mode,min_line_width_pt=.72,max_file_size_mb=10)
    (case/"spec.json").write_text(json.dumps(spec),encoding="utf8")
    (case/"plot.py").write_text(PLOT.replace("PLANE",str(plane)),encoding="utf8")
    cli=Path(__file__).resolve().parents[1]/"export_artwork.py"
    subprocess.run([sys.executable,"-B","-X","utf8",str(cli),"spec.json","plot.py","out"],
                   cwd=case,check=True,capture_output=True,timeout=120)
    report=json.loads((case/"out/preflight.json").read_text(encoding="utf8"))
    assert report["all_pass"] and report["checks"]["transparency"]["measured"]=="none"
    with pdf.open(case/"out/fields.pdf") as doc:
        assert len(doc)==1
        page=doc[0]
        assert bool(page.get_fonts()) == (mode=="embed")
        assert ("Field 2" in page.get_text()) == (mode=="embed")
        assert not any(image[1] for image in page.get_images())
        strokes=[p["width"] for p in page.get_drawings() if p.get("color") is not None]
        assert strokes and min(strokes)>=.72
        pix=page.get_pixmap(matrix=pdf.Matrix(2,2))
        colors=[]
        images=page.get_image_info()
        assert len(images)==2
        mins=[]
        for item in images:
            assert (item["width"],item["height"])==(780,780)
            x0,y0,x1,y1=item["bbox"]
            mins.append(780*72/max(x1-x0,y1-y0))
            color=pix.pixel(int(x0+x1),int(y0+y1))
            assert color[0]==255 and max(abs(v-191) for v in color[1:])<=1,color
            colors.append(color)
        assert min(mins)>=300 and abs(min(mins)-report["checks"]["dpi"]["measured"])<.01
        print(mode, "plane" if plane else "scalar", colors, round(min(mins),2), "dpi")

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as scratch:
        for font in ("embed","outline"):
            for plane in (False,True):
                run(Path(scratch),font,plane)
