"""Three-argument entry test. Reopen exported PDF paths, not just the exporter report."""
from pathlib import Path
import json, subprocess, sys, tempfile, shutil
try:
    import pymupdf as pdf
except ImportError:
    import fitz as pdf

DEMO="""from matplotlib import pyplot as plt
from matplotlib.collections import LineCollection
import numpy as np

def make_figure():
    fig,ax=plt.subplots(figsize=(5.4,4.4))
    ax.set(xlim=(0,4),ylim=(0,4),title="Control")
    ax.scatter([1,3],[3,3],c=[0.,1.],cmap="cool",s=90,alpha=.25,edgecolors="none")
    links=LineCollection([[(.5,2),(1.5,2)],[(2.5,2),(3.5,2)]],
         array=np.array([0.,1.]),cmap="cool",alpha=.25,linewidths=[.1,.2])
    ax.add_collection(links)
    ax.plot([.5,1.5],[.5,.5],color=(1.,0.,0.,.7),alpha=.3,lw=1.8)
    ax.text(2,1,"Label",bbox=dict(facecolor="blue",alpha=.5,lw=.1))
    return fig
"""
def verify(root):
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp)
        # The contest runs the root entry without relying on the package context.
        shutil.copy2(root/"export_artwork.py",base/"export_artwork.py")
        (base/"plot.py").write_text(DEMO,encoding="utf8")
        spec=dict(journal="Test only",file_name="panel.pdf",format="PDF",width_mm=89,
                  max_height_mm=180,dpi=300,color_mode="RGB",compression=None,
                  transparency_allowed=False,fonts="embed",min_line_width_pt=.7,max_file_size_mb=5)
        (base/"spec.json").write_text(json.dumps(spec),encoding="utf8")
        args=[sys.executable,"-X","utf8","export_artwork.py","spec.json","plot.py","out"]
        proc=subprocess.run(args,cwd=base,capture_output=True,timeout=120)
        assert proc.returncode==0,proc.stderr[-400:]
        report=json.loads((base/"out/preflight.json").read_text(encoding="utf8"))
        with pdf.open(base/"out/panel.pdf") as doc:
            page=doc[0]
            paths=page.get_drawings()
            def colors(key):
                return {tuple(round(v,3) for v in d[key]) for d in paths if d.get(key)}
            pair={(1.,.75,1.),(.75,1.,1.)}
            checks=dict(spot_colors=pair<=colors("fill"),line_colors=pair<=colors("color"),
                        explicit_alpha=(1.,.7,.7) in colors("color"),label_box=(.5,.5,1.) in colors("fill"),
                        line_floor=min(d["width"] for d in paths if d.get("color") is not None)>=.7,
                        vector_text=not page.get_images() and "Control" in page.get_text(),
                        summary=report["all_pass"] is True and all(v["pass"] for v in report["checks"].values()))
        print(json.dumps(checks))
        return checks

if __name__=="__main__":
    assert all(verify(Path(__file__).resolve().parents[1]).values())
