"""Check repeated names in a batch of mixed TIFF resolutions."""
from pathlib import Path as P
import json,sys,subprocess
from PIL import Image
pkg=P(sys.argv[1]).resolve()
base=P(sys.argv[2]).resolve()
src=base/'src';w=base/'work';out=base/'out'
src.mkdir(parents=True,exist_ok=True)
plot=src/'plot.py'
plot.write_text('from matplotlib.figure import Figure\ndef make_figure():\n    f=Figure()\n    ax=f.subplots()\n    ax.plot([0,1,2],[1,2,2])\n    return f\n',encoding='utf8')
specs=[{'file_name':'identical.tif','width_in':3,'height_in':2,'dpi':dpi} for dpi in (150,250)]
case=src/'case.json'
roles={"case_id":"dupes","cases":[{"requirements":row,"plot_script":"plot.py","output_dir":"images"} for row in specs],"output_contract":{"type":"object","additionalProperties":False,"required":["case_id","status","all_pass","artifacts","checks"],"properties":{"case_id":{"type":"string"},"status":{"enum":["completed","partial","failed"]},"all_pass":{"type":"boolean"},"artifacts":{"type":"array","items":{"type":"string"}},"checks":{"type":"object"}}}}
case.write_text(json.dumps(roles),encoding='utf8')
run=subprocess.run([sys.executable,'-B',str(pkg/'scripts/artwork_toolkit.py'),'run','--case',str(case),'--work',str(w),'--output',str(out)],capture_output=True,encoding='utf8',errors='replace')
(base/'log.txt').write_text(run.stdout+'\n'+run.stderr,encoding='utf8')
assert run.returncode==0,run.stderr[-300:]
data=json.loads((out/'result.json').read_text(encoding='utf-8'))
assert set(data)==set(roles['output_contract']['required'])
actual=[]
for rel in data["artifacts"]:
 p=out/rel
 assert p.is_file()
 if p.suffix=='.tif':
  with Image.open(p) as f:actual.append(f.size)
print("Duplicate targets",actual,data['status'],data['all_pass'])
assert len(data["artifacts"])==3 and actual==[(450,300),(750,500)]
assert not (out/'identical.tif').exists()
assert data['status']=='completed' and data['all_pass']

