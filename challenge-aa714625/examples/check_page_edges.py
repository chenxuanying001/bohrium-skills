"""Export an external legend and a figure with an out-of-layout annotation."""
from pathlib import Path
import json,subprocess,sys,tempfile
import numpy as np
try:
    import pymupdf as pdf
except ImportError:
    import fitz as pdf

SAMPLE="""import matplotlib.pyplot as plt
import numpy as np
def make_figure():
    fig,(a,b)=plt.subplots(1,2,figsize=(7.2,4.1))
    fig.subplots_adjust(wspace=.52,bottom=.2,top=.8,left=.1,right=.9)
    ln,=a.plot([0,1,2],[0,2,1],marker='o',lw=.15,mew=.15,label='Sample')
    a.set(xlabel='Delay (ms)',ylabel='Output (Ω)',title='Panel A')
    a.grid(lw=.1)
    h=b.pcolormesh(np.arange(12).reshape(3,4),cmap='Blues')
    b.set(xlabel='Index',title='Panel B')
    cb=fig.colorbar(h,ax=b)
    cb.set_label('Power (μW)')
    b.set_yticks([1.0,2.0])
    fig.suptitle('Collective response Δ',fontsize=12,y=1.035)
    fig.text(.5,-.02,'Shared footer ±',ha='center',fontsize=8)
    # EXTRA
    return fig
"""
EXTRAS={'legend':'fig.legend(handles=[ln],bbox_to_anchor=(1.02,.5),loc="center left",title="External").set_in_layout(False)',
'right':'b.annotate("Outside",xy=(1,1.05),xytext=(82,7),textcoords="offset points",xycoords="axes fraction",annotation_clip=False,arrowprops=dict(arrowstyle="->",lw=.15)).set_in_layout(False)'}

def inspect(root, base, kind, width):
    """Reopen the deliverable, including the full border, independently of preflight."""
    case=base/(kind+str(width))
    case.mkdir()
    spec=dict(journal="Edge regression",file_name="panel.pdf",format="PDF",
              width_mm=width,max_height_mm=100,dpi=300,color_mode="RGB",
              compression=None,transparency_allowed=False,fonts="embed",
              min_line_width_pt=.75,max_file_size_mb=5)
    (case/"plot.py").write_text(SAMPLE.replace("# EXTRA",EXTRAS[kind]),encoding="utf8")
    (case/"spec.json").write_text(json.dumps(spec),encoding="utf8")
    proc=subprocess.run([sys.executable,"-X","utf8",str(root/"export_artwork.py"),
                         "spec.json","plot.py","out"],cwd=case,timeout=120,capture_output=True)
    assert proc.returncode==0,proc.stderr[-400:]
    report=json.loads((case/"out/preflight.json").read_text(encoding="utf8"))
    with pdf.open(case/"out/panel.pdf") as doc:
        page=doc[0]
        text=' '.join(page.get_text().split())
        required=["Panel A","Panel B","Output","Ω","Power","μW","Delay","Index","Δ","Shared footer","±"]
        required.extend(["Sample","External"] if kind=="legend" else ["Outside"])
        paths=page.get_drawings()
        strokes=[float(p["width"]) for p in paths if p.get("color") is not None and p.get("width") is not None]
        pix=page.get_pixmap(matrix=pdf.Matrix(2,2),alpha=False)
        pixels=np.frombuffer(pix.samples,np.uint8).reshape(pix.height,pix.width,-1)
        rows,cols=np.where(np.min(pixels,axis=-1)<220)
        margin=min(int(cols.min()),int(rows.min()),int(pix.width-cols.max()-1),int(pix.height-rows.max()-1))
        result=dict(labels=all(x in text for x in required),border=margin>=2,
                    single_page=len(doc)==1 and abs(page.rect.width*25.4/72-width)<.5,
                    unflattened=bool(strokes) and not page.get_images(),
                    measured_line_width=bool(strokes) and min(strokes)>=.75 and
                      abs(min(strokes)-report["checks"]["min_line_width_pt"]["measured"])<1.e-4,
                    embedded=all(f[2]!="Type3" and bool(doc.extract_font(f[0])[3])
                                 for f in page.get_fonts(full=True)),
                    report=report["all_pass"] is True and all(c["pass"] for c in report["checks"].values()))
        if kind=="legend" and result["labels"]:
            legend=page.search_for("External")[0]
            scale=page.search_for("Power")[0]
            result["separate_colorbar"]=legend.x0>scale.x1
        print(json.dumps(dict(width=width,case=kind,border_pixels=margin,**result)),flush=True)
        return all(result.values())


def run(root):
    with tempfile.TemporaryDirectory() as d:
        return [inspect(root,Path(d),k,w) for k,w in (("legend",89),("right",172))]


if __name__=="__main__":
    assert all(run(Path(__file__).resolve().parents[1]))
