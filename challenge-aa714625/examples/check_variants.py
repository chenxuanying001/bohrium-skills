"""Local regression fixtures. All measurements originate from newly exported files."""
from pathlib import Path as P
import sys,json,subprocess,re
from PIL import Image
from pypdf import PdfReader
pkg=P(sys.argv[1]).resolve();base=P(sys.argv[2]).resolve();base.mkdir(parents=True,exist_ok=True)
src=base/"src";src.mkdir(exist_ok=True)
def dump(p,v):p.write_text(json.dumps(v,ensure_ascii=False,indent=2),encoding='utf8')
def read(p):return json.loads(p.read_text(encoding='utf8'))
plot=src/'example.py'
plot.write_text("""from matplotlib import pyplot as plt
def make_figure():
    fig, ax = plt.subplots(figsize=(6.0, 4.0))
    ax.set(xlabel='Time (s)',ylabel='Voltage (mV)',title='Pulse A')
    ax.plot([0,1,2],[2,1,3],marker='o',lw=.95)
    return fig
""",encoding='utf8')
specs=[
 {"file_name":"mixed.tiff","width_mm":76.2,"height_cm":6.35,"dpi":200,"compression":"LZW"},
 {"file_name":"bounds.eps","width_mm":88,"height_mm":64,"dpi":200,"color_mode":"CMYK"},
 {"file_name":"mixed.pdf","physical_size":{"width":{"value":3.5,"unit":"in"},"height":{"value":55,"unit":"mm"}},"dpi":300},
 {"file_name":"small.pdf","width_mm":86,"height_mm":60,"max_file_size_bytes":50}
]
cases=[]
for i,sp in enumerate(specs):
 spec=src/f'req{i}.json';dump(spec,sp)
 cases.append({"requirements_json":spec.name,"plot_script":plot.name})
case=src/'case.json';dump(case,{"case_id":"isolated-fixtures","cases":cases,"output_contract":{"required":["case_id","status","all_pass","summary"]}})
out=base/"out";w=base/"w"
cmd=[sys.executable,'-B',str(pkg/'scripts/artwork_toolkit.py'),'run','--case',str(case),'--output',str(out),'--work',str(w)]
c=subprocess.run(cmd,capture_output=True,encoding="utf8",errors="replace")
(base/'log.txt').write_text(c.stdout+'\n'+c.stderr,encoding='utf8')
if c.returncode!=0:print(c.stderr[-500:]);sys.exit(1)
pf=read(out/'preflight.json');results={}
with Image.open(out/'mixed.tiff') as im:
 results['tiff_actual_px']=list(im.size)
 results['mixed_units_match']=im.size==(600,500) and im.tag_v2[259]==5
eps=(out/'bounds.eps').read_text(encoding='latin1')
def coords(key):
 return list(map(float,re.search('^%%'+key+r':\s*(.*)$',eps,re.M).group(1).split()))
small=coords('BoundingBox');large=coords('HiResBoundingBox')
results['eps_bounds']=[small,large];results['eps_encloses']=all(a<=b for a,b in zip(small[:2],large[:2])) and all(a>=b for a,b in zip(small[2:],large[2:]))
page=PdfReader(out/'mixed.pdf').pages[0]
results['pdf_actual_mm']=[round(float(v)*25.4/72,3) for v in [page.mediabox.width,page.mediabox.height]]
results['nested_dimensions_match']=all(abs(a-b)<0.01 for a,b in zip(results['pdf_actual_mm'],[88.9,55]))
results['pdf_label_visible']='Pulse A' in page.extract_text()
results['case_status']=[r['all_pass'] for r in pf['multi_case_runs']]
results['last_case_limit_detected']=results['case_status'][-1]==False
results['aggregate_consistent']=pf['all_pass']==all(x['pass'] for x in pf['checks'].values())==read(out/'result.json')['all_pass'] and pf['summary']['failed_checks']>0
dump(base/'actual.json',results);print(json.dumps(results))
assert all(v for v in results.values() if type(v) is bool)

