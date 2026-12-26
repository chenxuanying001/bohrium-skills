"""Export and reopen synthetic figures. All generated files live outside the Skill."""
from pathlib import Path
import json, re, sys, tempfile
from PIL import Image
import matplotlib as mpl
import matplotlib.pyplot as plt
try:
    import pymupdf as pdf
except ImportError:
    import fitz as pdf

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts.spec_parser import parse_spec_dict
from scripts.figure_adapter import prepare_figure
from scripts.exporters import export_figure_to_target
from scripts.preflight_inspector import run_preflight_inspection

plot = """
import matplotlib.pyplot as plt
def make_figure():
    plt.style.use("default")
    plt.rcParams.update({"savefig.bbox":"tight", "pdf.fonttype":3, "ps.fonttype":3})
    fig,ax=plt.subplots(figsize=(3,5))
    ax.axvspan(.1,.4, color=(1,0,0,.25),lw=.2)
    ax.axvspan(.5,.8, color=(0,0,1,.50),lw=.2)
    ax.plot([0,1,2],[.2,.5,.1],linewidth=.10,label="Signal",rasterized=True)
    ax.errorbar([1],[.5],yerr=.1,capsize=2,elinewidth=.1)
    ax.grid(True, alpha=.28,linewidth=.1)
    ax.set(xlabel="Time (s)",ylabel="Current (A)",title="Pulse A")
    ax.legend(framealpha=.8)
    return fig
"""

def check(d):
    src=d/"plot.py"
    src.write_text(plot,encoding="utf8")
    for name, mode in [("alpha.tif",None),("ink.tif","CMYK"),("clash.tif","RGB"),
                       ("embed.pdf","embed"),("embed.eps","embed"),("outline.pdf","outline"),("outline.eps","outline")]:
        raster=name.endswith(".tif")
        req=dict(file_name=name,width_mm=76.2,max_height_mm=62,dpi=300,
                 transparency_allowed=False,min_line_width_pt=.65)
        if raster:
            req.update(color_mode={"value":mode} if mode else None,compression="LZW",min_line_width_pt=None,
                       dpi={"value":200,"unit":"ppi"},transparency_allowed=mode!="CMYK",
                       transparent_background=mode!="CMYK")
        else:
            req["fonts"]=mode
        spec=parse_spec_dict(req)
        dest=d/name
        with mpl.rc_context():
            fig,prov=prepare_figure(src,spec)
            try:
                meta=export_figure_to_target(fig,spec,dest)
            finally:
                plt.close(fig)
        if raster:
            report=run_preflight_inspection(dest,spec,meta,prov)
            with Image.open(dest) as im:
                assert im.size==(600,488) and im.tag_v2[259]==5 and round(im.tag_v2[282])==200
                assert im.mode==(mode or "RGBA")
                if mode is None: assert im.getchannel("A").getextrema()==(0,255)
            assert report["checks"]["transparency"]["pass"]==(mode!="RGB")
        elif name.endswith(".pdf"):
            with pdf.open(dest) as doc:
                page=doc[0]
                assert len(doc)==1 and abs(page.rect.width*25.4/72-76.2)<.01 and page.rect.height*25.4/72<=62.001
                assert not page.get_images() and bool(page.get_fonts())==(mode=="embed")
                assert ("Pulse A" in page.get_text())==(mode=="embed")
                drawings=page.get_drawings()
                widths=[s["width"] for s in drawings if s.get("type") in {"s","fs"}]
                assert min(widths)>=.64999
                fills=[s["fill"] for s in drawings if s.get("fill")]
                assert any(max(abs(c-w) for c,w in zip(rgb,(1,.75,.75)))<.005 for rgb in fills)
                assert all(s.get("fill_opacity") in (None,1) and s.get("stroke_opacity") in (None,1) for s in drawings)
        else:
            raw=dest.read_text(encoding="latin1")
            assert "colorimage" not in raw and ("/sfnts" in raw)==(mode=="embed")
            bounds=list(map(float,re.search(r"%%HiResBoundingBox: (.*)",raw)[1].split()))
            assert abs(bounds[2]*25.4/72-76.2)<.01 and bounds[3]*25.4/72<=62
            assert min(float(x) for x in re.findall(r"([\d.]+) setlinewidth",raw) if float(x)>0)>=.65
        print(name, "OK")
    tmp=d/"missing.tif"
    Image.new("RGB",(50,50),"white").save(tmp)
    report=run_preflight_inspection(tmp,parse_spec_dict({"file_name":tmp.name,"width_mm":90}),{}, {})
    assert not report["all_pass"] and report["checks"]["physical_size"]["measured"] is None
    print("TIFF without physical resolution correctly rejected")

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as scratch:
        check(Path(scratch))

