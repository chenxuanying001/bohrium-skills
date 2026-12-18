"""Bind the reviewed SVG, visible preview pixels and reusable rules to a single build."""
import hashlib,json,math
from pathlib import Path

def digest(buf):
    return hashlib.sha256(buf).hexdigest()

def preview(path):
    from PIL import Image
    with Image.open(path) as im:
        if im.format!='PNG' or getattr(im,'n_frames',1)!=1:
            raise ValueError('Single-frame PNG required')
        rgba=im.convert('RGBA')
        if not rgba.getchannel('A').getbbox():
            raise ValueError('All pixels are transparent')
        return dict(size=list(im.size),pixels=digest(rgba.tobytes()))

def capture(records,config,mapping):
    panels=[]
    for r in records:
        row={'id':str(r['figure_id']),'operation':r.get('operation'),
             'assets':r.get('placed_asset_counts',{}),
             'objects':[{k:nd.get(k) for k in ('node_id','label','object_type','asset_allocations')}
                        for nd in r.get('node_bindings',[]) if isinstance(nd,dict)]}
        for kind in ('svg','png'):
            rel=r.get('output_'+kind+'_rel')
            if not rel:continue
            file=Path(r['output_'+kind])
            row[kind]={'name':str(rel)}
            try:
                if kind=='png': row[kind].update(preview(file))
                else:row[kind]['sha256']=digest(file.read_bytes())
            except (ValueError,OSError) as exc:
                row[kind]['read_error']=str(exc)
        panels.append(row)
    return dict(panels=panels,style=digest(Path(config).read_bytes()),mapping=digest(Path(mapping).read_bytes()))

def verify(pairs,output,style,mapping,planned):
    errors=[]
    panels=pairs.get('panels',[])
    order=[p['id'] for p in panels]
    if order!=[str(p.get('figure_id')) for p in planned] or len(set(order))!=len(order):
        errors.append('Panel order or identity differs from the reviewed build.')
    for kind,path in [('style',style),('mapping',mapping)]:
        try:
            if digest(path.read_bytes())!=pairs.get(kind):
                errors.append(f'Rebuild after changing {kind} rules.')
        except OSError:
            errors.append(f'Cannot read {kind} rules.')
    owner={}
    for p in panels:
        if 'png' in p: owner.setdefault(p['png'].get('pixels'),[]).append(p['id'])
    for p in panels:
        for kind in ('svg','png'):
            ref=p.get(kind)
            if not ref:continue
            target=(output/ref['name']).resolve()
            tag=p['id']+' '+kind
            try:
                if not target.is_relative_to(output.resolve()) or ref.get('read_error'):
                    errors.append(tag+' missing, unreadable or outside output')
                    continue
                if kind=='svg':
                    if digest(target.read_bytes())!=ref['sha256']:
                        errors.append(tag+' changed. Re-render the matching PNG.')
                else:
                    now=preview(target)
                    if now['size']!=ref['size'] or now['pixels']!=ref['pixels']:
                        candidates=owner.get(now['pixels'],[])
                        errors.append(tag+' preview mismatch. '+('Matches '+', '.join(candidates) if candidates else 'Rebuild the panel.'))
            except (OSError,ValueError,KeyError) as exc:
                errors.append(tag+' cannot verify: '+str(exc))
    return errors
