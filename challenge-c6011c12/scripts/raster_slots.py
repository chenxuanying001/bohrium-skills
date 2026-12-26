"""Place exact artwork in designated PNG slots. Locations use source pixels, right/bottom excluded."""
from collections import Counter
from pathlib import Path
from hashlib import sha256
import tempfile


def rectangle(region, size):
    x,y,w,h = (round(float(region.get(k,region.get(k[0],0)))) for k in ("x","y","width","height"))
    if min(x,y)<0 or min(w,h)<=0 or x+w>size[0] or y+h>size[1]:
        raise ValueError(f"Registered rectangle {x,y,w,h} is outside {size}.")
    return (x,y,x+w,y+h)


def intersects(a,b):
    return a[0]<b[2] and b[0]<a[2] and a[1]<b[3] and b[1]<a[3]


def exact_slots(plan):
    return [s for s in plan.get("placement_slots",[]) if s.get("asset_id") and not s.get("require_model_ink")]


def write_panel(plan, background, path, catalog, render):
    from PIL import Image,ImageOps
    from image_gen_orchestrator import prepare_symbol_or_file_as_png
    with Image.open(background) as original:
        img=original.convert("RGBA")
        dpi=plan.get("preview_dpi") or original.info.get("dpi",(96,96))[0]
    dpi=float(dpi)
    if not 1<=dpi<=2400:
        raise ValueError("Invalid density. Set preview_dpi within 1 to 2400.")
    occupied=[rectangle(r,img.size) for k in ("protected_regions","empty_guard_zones","text_free_zones") for r in plan.get(k,[])]
    occupied.extend(rectangle(r,img.size) for r in plan.get("placement_slots",[]) if r.get("require_model_ink"))
    slots=exact_slots(plan)
    by_id=Counter(str(s["asset_id"]) for s in slots)
    for rule in plan.get("required_assets",[]):
        aid=str(rule["asset_id"])
        if aid not in by_id:
            continue
        node=rule.get("node_id")
        count=sum(str(s["asset_id"])==aid and (node is None or str(s.get("node_id"))==str(node)) for s in slots)
        if count!=int(rule.get("required_count",1)):
            raise ValueError(f"Expected count for {aid} at node {node} differs from assigned rectangles.")
    bindings=[]
    seen=set()
    icons={}
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        for i,slot in enumerate(slots):
            aid=str(slot["asset_id"])
            name=str(slot.get("slot_id",f"slot_{i+1}"))
            node=str(slot.get("node_id",name))
            box=rectangle(slot,img.size)
            if name in seen or any(intersects(box,r) for r in occupied):
                raise ValueError(f"Duplicate or overlapping assignment for {name}. Check data and label regions.")
            seen.add(name)
            occupied.append(box)
            if aid not in icons:
                if aid not in catalog:
                    raise ValueError(f"Unknown artwork {aid} at {name}")
                e=catalog[aid]
                f=Path(folder)/f"icon_{i}.png"
                info=prepare_symbol_or_file_as_png(e.get("source_path"),e.get("svg_symbol_xml"),e.get("viewBox"),f,render)
                if not info:
                    raise ValueError(f"Unreadable artwork {aid}")
                with Image.open(f) as ref:
                    icons[aid]=ref.convert("RGBA")
            x,y,u,v=box
            mark=ImageOps.contain(icons[aid],(u-x,v-y),Image.Resampling.LANCZOS)
            before=img.crop(box)
            img.alpha_composite(mark,(x+(u-x-mark.width)//2,y+(v-y-mark.height)//2))
            crop=img.crop(box)
            if before.tobytes()==crop.tobytes():
                raise ValueError(f"No visible change at {name}. Use a blank slot with sufficient contrast.")
            obj=str(slot.get("object_type") or aid)
            proof=dict(asset_id=aid,slot_id=name,world_bbox=list(box),pixel_sha256=sha256(crop.tobytes()).hexdigest(),object_type=obj)
            bindings.append(dict(node_id=node,label=str(slot.get("label","")),object_type=obj,world_bbox=list(box),
                                 asset_allocations=[dict(asset_id=aid,count=1,object_type=obj)],slots=[proof]))
    img.save(path,format="PNG",dpi=(dpi,dpi))
    errors=check_published_png(path,plan,bindings)
    if errors:
        raise ValueError(" | ".join(errors))
    return dict(by_id),bindings


def check_published_png(path,plan,bindings):
    from PIL import Image
    errors=[]
    with Image.open(path) as im:
        frame=im.convert("RGBA")
        if plan.get("preview_dpi") and any(abs(float(v)-float(plan["preview_dpi"]))>0.1 for v in im.info.get("dpi",(0,0))):
            errors.append("PNG print density changed")
    slots=exact_slots(plan)
    records=[(str(item["node_id"]),sl) for item in bindings for sl in item.get("slots",[])]
    if len(slots)!=len(records):
        errors.append("Missing or surplus exact icon evidence")
    for i,(slot,(node,proof)) in enumerate(zip(slots,records)):
        box=rectangle(slot,frame.size)
        sid=str(slot.get("slot_id",f"slot_{i+1}"))
        if (node!=str(slot.get("node_id",sid)) or sid!=proof["slot_id"] or str(slot["asset_id"])!=proof["asset_id"]
                or list(box)!=proof["world_bbox"] or sha256(frame.crop(box).tobytes()).hexdigest()!=proof["pixel_sha256"]):
            errors.append(f"Icon or placement changed at {sid}")
    if plan.get("protected_regions"):
        src=plan.get("source_raster")
        if not src or not Path(src).is_file():
            return errors+["Missing original image for protected-region comparison"]
        with Image.open(src) as im:
            source=im.convert("RGBA")
        if source.size!=frame.size:
            return errors+["Source dimensions changed"]
        for region in plan["protected_regions"]:
            box=rectangle(region,frame.size)
            if source.crop(box).tobytes()!=frame.crop(box).tobytes():
                errors.append(f"RGBA mismatch at {box}")
    return errors
