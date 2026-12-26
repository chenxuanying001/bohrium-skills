"""Synthetic TIFF and physical metadata checks. No external files needed."""
import json,tempfile,sys
from pathlib import Path

def run(tmp,strict=True):
    from PIL import Image,ImageDraw,TiffImagePlugin
    from scripts.preflight_inspector import inspect_tiff_file
    from scripts.spec_parser import parse_spec_dict
    samples={}
    im=Image.new('RGB',(600,300),'white')
    draw=ImageDraw.Draw(im)
    draw.line((40,200,300,85,560,170),fill='navy',width=6)
    for case in ('dpi','cm','ratio','extra_page','missing_scale'):
        file=tmp/(case+'.tif')
        spec=parse_spec_dict(dict(file_name=file.name,format='TIFF',width_mm=50.8,height_mm=25.4,dpi=300,color_mode='RGB'))
        tags=TiffImagePlugin.ImageFileDirectory_v2()
        if case!='missing_scale':
            tags[296]={'ratio':1,'cm':3}.get(case,2)
            tags[282]=tags[283]=300/2.54 if case=='cm' else 300
        im.save(file,tiffinfo=tags,save_all=True,append_images=[im.copy()] if case=='extra_page' else [])
        checks,_=inspect_tiff_file(file,spec,{}, {})
        samples[case]=all(checks[key]['pass'] for key in ('file_readable','format','dpi','physical_size'))
    print(json.dumps(samples))
    if strict:assert samples=={'dpi':True,'cm':True,'ratio':False,'extra_page':False,'missing_scale':False}
if __name__=='__main__':
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    with tempfile.TemporaryDirectory() as d:run(Path(d))
