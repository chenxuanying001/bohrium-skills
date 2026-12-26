#!/usr/bin/env python3
"""Read back exported journal artwork. Use scalar physical measurements in the public report."""
from __future__ import annotations
import re
import math
from pathlib import Path
from PIL import Image
from .pdf_compat import get_pymupdf_module
from .preflight_inspector import _pdf_font_is_embedded, _eps_font_coverage, _pypdf_journal_evidence


def journal_contract(spec):
    raw=spec.raw
    return {"width_mm","max_height_mm","format","file_name","max_file_size_mb"} <= raw.keys()


def _journal_eps_resolutions(body):
    """Read the two painted axis lengths, including native-image affine matrices."""
    # Matplotlib emits [a b c d tx ty] concat, then sx sy scale. Native
    # (unresampled) images often use unit scale and encode size in concat.
    matrix = (1., 0., 0., 1., 0., 0.)
    scale = None
    resolutions = []
    for raw in body.splitlines():
        line = raw.strip()
        if line == "gsave" or line == "grestore":
            matrix, scale = (1., 0., 0., 1., 0., 0.), None
        elif line.startswith("[") and line.endswith("] concat"):
            values = line[1:-8].split()
            if len(values) == 6:
                matrix = tuple(map(float, values))
        elif line.endswith(" scale") and len(line.split()) == 3:
            sx, sy = map(float, line.split()[:2])
            scale = abs(sx) * math.hypot(*matrix[:2]), abs(sy) * math.hypot(*matrix[2:4])
        elif scale and " 8 " in line:
            # A /DataString declaration may occur between scale and dimensions.
            match = re.match(r"^(\d+)\s+(\d+)\s+8\s*\[", line)
            if match and min(scale) > 0:
                resolutions.append(min(72 * int(match[i+1]) / scale[i] for i in (0, 1)))
                scale = None
    return resolutions


def journal_readback(path: Path, spec, full):
    """Measure the final bytes, independently of the requested canvas or drawing defaults."""
    raw=spec.raw
    fmt=spec.target_format
    ck={}
    def add(name,required,measured,ok):
        ck[name]={"required":required,"measured":measured,"pass":bool(ok)}
    def limit(key,prefix):
        return f"{prefix} {float(raw[key]):g}"
    is_vector=fmt in ("PDF","EPS")
    target_width=float(raw["width_mm"])
    max_height=float(raw["max_height_mm"])
    resolution=float(raw.get("dpi",300))
    width=height=None
    no_alpha=False
    img_dpi=[]
    minimum=None
    font_status="unverified"
    embed=outline=False
    pages=0
    valid=True
    raw_format=str(raw["format"]).upper()
    if fmt=="TIFF":
        with Image.open(path) as im:
            # run_preflight_inspection already decoded every row of this TIFF.
            if not full.get("checks",{}).get("file_readable",{}).get("pass"):
                im.load()
            seen=im.format
            pages=im.n_frames
            tags=im.tag_v2
            unit=int(tags.get(296,2))
            scale={2:1.0,3:2.54}.get(unit,0)
            xdpi,ydpi=[float(tags.get(k,0))*scale for k in (282,283)]
            if min(xdpi,ydpi)>0:
                width,height=25.4*im.width/xdpi,25.4*im.height/ydpi
            mode={"L":"Grayscale"}.get(im.mode,im.mode)
            compression={1:"none",5:"LZW",8:"Deflate",32946:"Deflate",32773:"PackBits"}.get(tags.get(259,1),"other")
            no_alpha="A" not in im.getbands() and "transparency" not in im.info
            add("dpi",raw["dpi"],round(min(xdpi,ydpi),6),all(abs(d-resolution)<0.5 for d in (xdpi,ydpi)))
            add("color_mode",raw["color_mode"],mode,mode==raw["color_mode"])
            if raw.get("compression") is not None:
                add("compression",raw["compression"],compression,compression.upper()==str(raw["compression"]).upper())
    elif fmt=="PDF" and get_pymupdf_module()[0] is None:
        evidence = _pypdf_journal_evidence(path)
        seen = "PDF" if evidence["readable"] else "unknown"
        pages = evidence["page_count"]
        width,height = [float(v)*25.4/72 for v in evidence["mediabox_pt"]]
        valid = evidence["readable"] and bool(evidence["vector_path_count"])
        img_dpi = evidence["xobj_dpis"]
        if len(evidence["xobj_details"]) != len(img_dpi):
            add("dpi",limit("dpi",">="),None,False)
        no_alpha = not evidence["non_opaque_alpha"]
        minimum = min(evidence["stroked_widths"],default=None)
        text = evidence["extracted_text"].strip()
        embed = bool(evidence["font_names"] and text and "\ufffd" not in text and
                     not evidence["unembedded_fonts"] and not evidence["type3_fonts"])
        outline = valid and not evidence["font_names"] and not text
        font_status = "embedded" if embed else "outline" if outline else "unverified"
    elif fmt=="PDF":
        lib,_=get_pymupdf_module()
        with lib.open(str(path)) as doc:
            seen="PDF" if doc.is_pdf else "unknown"
            pages=doc.page_count
            page=doc[0]
            width,height=(v*25.4/72 for v in (page.rect.width,page.rect.height))
            fs=page.get_fonts(full=True)
            txt=page.get_text("text").strip()
            draws=page.get_drawings()
            ws=[float(d["width"]) for d in draws if d.get("type") in ("s","fs") and d.get("width") is not None and d.get("color") is not None]
            if ws:minimum=min(ws)
            embed=bool(fs and txt and "\ufffd" not in txt and all(str(f[2]).lower()!="type3" and _pdf_font_is_embedded(doc,f[0]) for f in fs))
            outline=bool(not fs and not txt and draws)
            if outline:font_status="outline"
            elif embed:font_status="TrueType" if all(str(f[1]).lower() in ("ttf","ttc") for f in fs) else "embedded"
            elif fs:font_status="Type 3" if any(str(f[2]).lower()=="type3" for f in fs) else "unembedded or unreadable"
            valid=bool(draws) and not doc.needs_pass
            no_alpha=not any(int(f[1]) for f in page.get_images(full=True))
            for idx in range(1,doc.xref_length()):
                obj=doc.xref_object(idx)
                if re.search(r"/SMask\s+(?!/None)(?:\d+\s+\d+\s+R|<<)",obj) or any(float(a)<1.0 for a in re.findall(r"/(?:ca|CA)\s+([0-9.]+)",obj)):
                    no_alpha=False
            for info in page.get_image_info():
                a,b,c,d,_,_=info["transform"]
                if math.hypot(a,b)>0 and math.hypot(c,d)>0:
                    img_dpi.append(min(72*info["width"]/math.hypot(a,b),72*info["height"]/math.hypot(c,d)))
    else:
        text=path.read_bytes().decode("latin1")
        seen="EPS" if text.startswith("%!PS-Adobe") and "EPSF" in text.splitlines()[0] else "unknown"
        pages=len(re.findall(r"^%%Page:",text,re.M)) or int(seen=="EPS")
        match=re.search(r"^%%HiResBoundingBox:\s*([-\d. ]+)$",text,re.M) or re.search(r"^%%BoundingBox:\s*([-\d. ]+)$",text,re.M)
        if match:
            x,y,x2,y2=map(float,match[1].split())
            width,height=(x2-x)*25.4/72,(y2-y)*25.4/72
        body=text.split("%%EndProlog")[-1]
        types=re.findall(r"/FontType\s+(\d+)\s+def",text)
        glyphs=re.search(r"(?<![/\w])(?:glyphshow|show|ashow|xshow|xyshow)\b",body)
        coverage = _eps_font_coverage(text)
        embed=bool(types and set(types)=={"42"} and coverage["ok"] and glyphs)
        outline=not types and not glyphs and not re.search(r"(?<!/)\b(?:selectfont|setfont|findfont)\b",body)
        font_status="outline" if outline else ("TrueType" if embed else "unembedded or unreadable")
        widths=[float(x) for x in re.findall(r"([0-9]*\.?[0-9]+)\s+setlinewidth\b",body)]
        if widths: minimum=min(widths)
        no_alpha=not re.search(r"\.(?:setopacityalpha|setshapealpha|setfillconstantalpha|setstrokeconstantalpha)\b",body)
        valid=bool(re.search(r"\b(?:moveto|lineto|curveto|stroke|fill|m|l)\b",body) and ("showpage" in body or "%%EOF" in body))
        img_dpi = _journal_eps_resolutions(body)
        if len(re.findall(r"\bcolorimage\b",body)) > len(img_dpi):
            add("dpi",limit("dpi",">="),None,False)
    add("format",raw_format,seen,raw_format==seen and pages==1 and valid)
    add("width_mm",raw["width_mm"],round(width,6) if width else None,width and abs(width-target_width)<=0.5)
    add("height_mm",limit("max_height_mm","<="),round(height,6) if height else None,height and height<=max_height+1e-6)
    size=path.stat().st_size/1048576
    add("file_size_mb",limit("max_file_size_mb","<="),round(size,9),0<size<=float(raw["max_file_size_mb"]))
    if is_vector:
        req=str(raw.get("fonts","embed")).lower()
        add("fonts",req,font_status,embed if req=="embed" else outline if req=="outline" else False)
        if raw.get("min_line_width_pt") is not None:
            add("min_line_width_pt",limit("min_line_width_pt",">="),round(minimum,6) if minimum is not None else None,
                minimum is not None and minimum+1e-6>=float(raw["min_line_width_pt"]))
        if img_dpi and "dpi" not in ck:
            add("dpi",limit("dpi",">="),round(min(img_dpi),5),min(img_dpi)+1e-6>=resolution)
    if raw.get("transparency_allowed") is False:
        add("transparency","none","none" if no_alpha else "present",no_alpha)
    for key in ("file_readable","bounding_box_enclosure","embedded_bitmap_native_dpi","glyph_integrity","visual_completeness"):
        detail=full.get("checks",{}).get(key)
        if detail and not detail["pass"]:
            ck[key]={k:detail[k] for k in ("required","measured","pass")}
    return {"file":path.name,"checks":ck,"all_pass":all(c["pass"] for c in ck.values())}
